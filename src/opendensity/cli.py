# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Command-line interface."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import io
import math
import os
import signal
import sys
import threading
from collections.abc import Callable, Coroutine, Sequence
from decimal import ROUND_HALF_UP, Decimal, localcontext
from types import FrameType, TracebackType
from typing import Any, TextIO

from bleak.exc import (
    BleakBluetoothNotAvailableError,
    BleakBluetoothNotAvailableReason,
    BleakDeviceNotFoundError,
    BleakError,
)

from opendensity import __version__
from opendensity._device import STANDBY_TIMES, Device, check_offset
from opendensity._discovery import check_timeout, find, scan
from opendensity._models import LedBrightness, MeasurementResult, Reading
from opendensity.exceptions import MeasurementError, OpenDensityError
from opendensity.modes import FastMode, MeasurementMode, PreciseMode
from opendensity.streams import check_max_duration, no_reading_message

_EXPECTED = (OpenDensityError, BleakError, OSError, EOFError)

_UNAVAILABLE = {
    BleakBluetoothNotAvailableReason.NO_BLUETOOTH: (
        "No Bluetooth adapter was found. Check that the computer has one, that it is enabled and "
        "that the Bluetooth service is running."
    ),
    BleakBluetoothNotAvailableReason.NO_BLE_CENTRAL_ROLE: (
        "The Bluetooth adapter cannot connect to Bluetooth Low Energy devices. Use another adapter."
    ),
    BleakBluetoothNotAvailableReason.POWERED_OFF: (
        "Bluetooth is turned off. Turn it on and try again."
    ),
    BleakBluetoothNotAvailableReason.DENIED_BY_USER: (
        "Access to Bluetooth was denied. Allow this program to use Bluetooth in the system "
        "settings and try again."
    ),
    BleakBluetoothNotAvailableReason.DENIED_BY_SYSTEM: (
        "The system does not allow the use of Bluetooth. Ask the administrator of this computer."
    ),
    BleakBluetoothNotAvailableReason.DENIED_BY_UNKNOWN: (
        "Access to Bluetooth was denied. Check the Bluetooth permissions in the system settings."
    ),
}
_UNAVAILABLE_UNKNOWN = "Bluetooth is not available. Check that it is turned on and try again."

_FIND_TIMEOUT = 20.0
_SCAN_TIMEOUT = 10.0

_COLUMNS = (("Temperature", "°C"), ("Density", "g/cm^3"))


class _PromptInterrupted(BaseException):
    """Raised by the signal handler to abort a blocking prompt."""


class _Interrupt:
    """Convert SIGINT and SIGTERM into the cancellation of the running command."""

    def __init__(self) -> None:
        self.status: int | None = None
        self.prompting = False
        self._previous: dict[int, Any] = {}

    def __enter__(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        for signum in (signal.SIGINT, signal.SIGTERM):
            if signal.getsignal(signum) is not signal.SIG_IGN:
                self._previous[signum] = signal.signal(signum, self._handle)

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        for signum, handler in self._previous.items():
            signal.signal(signum, handler)

    def _handle(self, signum: int, _frame: FrameType | None) -> None:
        # A further signal must not interrupt the stop command or the disconnection.
        if self.status is not None:
            return
        self.status = 128 + signum
        if self.prompting:
            raise _PromptInterrupted
        if self._task is not None:
            self._loop.call_soon_threadsafe(self._task.cancel)

    def confirm(self, question: str) -> bool:
        """Request a yes-or-no confirmation on standard error; the default is no."""
        print(f"{question} [y/N] ", end="", file=sys.stderr, flush=True)
        try:
            self.prompting = True
            # An earlier signal has cancelled the task; a blocking prompt does not detect this.
            if self.status is not None:
                raise _PromptInterrupted
            # input() fails if a standard stream is missing. A missing answer is treated as no.
            missing = sys.stdin is None or sys.stdout is None or sys.stderr is None
            answer = "" if missing else input()
        except EOFError:
            answer = ""
        except _PromptInterrupted:
            raise asyncio.CancelledError from None
        finally:
            self.prompting = False
        confirmed = answer.strip().lower() in ("y", "yes")
        if not confirmed:
            print("Aborted.", file=sys.stderr)
        return confirmed


def _format(value: float, places: int) -> str:
    """Round half away from zero, based on the shortest decimal representation.

    >>> _format(1.0625, 3), _format(-0.0001, 3), _format(float("nan"), 3)
    ('1.063', '0.000', 'nan')
    """
    if not math.isfinite(value):
        return str(value)
    with localcontext() as context:
        # The precision is sufficient for the largest single and double precision numbers.
        context.prec = 400
        rounded = Decimal(repr(value)).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    if rounded == 0:
        rounded = abs(rounded)
    return f"{rounded:f}"


def _timestamp(reading: Reading) -> str:
    return reading.time.isoformat(timespec="seconds")


def _values(sample: Reading | MeasurementResult) -> list[str]:
    return [_format(sample.temperature, 1), _format(sample.density, 4)]


def _print_result(result: MeasurementResult) -> None:
    lines = [("Time", _timestamp(result.readings[-1]))]
    for (name, unit), value in zip(_COLUMNS, _values(result), strict=True):
        lines.append((name, f"{value} {unit}"))
    for name, text in lines:
        print(f"{name + ':':<14}{text}")


async def _find(args: argparse.Namespace) -> Device:
    return await find(args.serial, _FIND_TIMEOUT if args.timeout is None else args.timeout)


async def _scan(args: argparse.Namespace, _interrupt: _Interrupt) -> int:
    devices = await scan(_SCAN_TIMEOUT if args.timeout is None else args.timeout)
    if not devices:
        print(
            "No device found. Check that it is switched on, in range and not connected to "
            "another app or computer.",
            file=sys.stderr,
        )
    for device in devices:
        print(f"{device.serial or 'unknown'}  {device.address}")
    return 0


async def _write_readings(device: Device, args: argparse.Namespace, file: TextIO) -> None:
    header = [f"{name} ({unit})" for name, unit in _COLUMNS]
    print("Time", *header, sep=",", file=file, flush=True)
    # --continuous without a value results in an infinite duration.
    duration = asyncio.timeout(args.continuous)
    received = False
    try:
        async with duration, contextlib.aclosing(device.measure_continuously()) as readings:
            async for reading in readings:
                received = True
                print(_timestamp(reading), *_values(reading), sep=",", file=file, flush=True)
    except TimeoutError:
        if not duration.expired():
            raise
        if not received:
            raise MeasurementError(no_reading_message(args.continuous)) from None


async def _measure_continuously(device: Device, args: argparse.Namespace) -> int:
    if args.output is None:
        await _write_readings(device, args, sys.stdout)
        return 0
    # The file is opened after the connection has been established; a failed connection leaves an
    # existing file unchanged.
    try:
        file = open(args.output, "w", encoding="utf-8")  # noqa: SIM115
    except OSError as error:
        print(
            f"opendensity: error: The file {args.output} cannot be written: {error.strerror}.",
            file=sys.stderr,
        )
        return 1
    with file:
        await _write_readings(device, args, file)
    return 0


async def _measure(args: argparse.Namespace, _interrupt: _Interrupt) -> int:
    async with await _find(args) as device:
        if args.continuous is not None:
            return await _measure_continuously(device, args)
        mode: MeasurementMode = PreciseMode() if args.precise else FastMode()
        _print_result(await device.measure(mode=mode))
    return 0


def _print_led(brightness: int) -> None:
    levels: dict[int, str] = {level: level.name.lower() for level in LedBrightness}
    level = levels.get(brightness)
    text = str(brightness) if level is None else f"{level} ({brightness})"
    print(f"LED brightness:  {text}")


def _print_standby(seconds: int) -> None:
    print(f"Standby time:    {seconds} s")


async def _settings(args: argparse.Namespace, _interrupt: _Interrupt) -> int:
    async with await _find(args) as device:
        brightness = await device.led()
        seconds = await device.standby()
        adjustment = await device.adjustment()
        battery = "unknown" if device.battery is None else f"{device.battery} %"
    _print_led(brightness)
    _print_standby(seconds)
    print(f"Offset:          {adjustment.offset:.9g} g/cm^3")
    print(f"Gain:            {adjustment.gain:.9g}")
    print(f"Battery:         {battery}")
    return 0


async def _led(args: argparse.Namespace, _interrupt: _Interrupt) -> int:
    async with await _find(args) as device:
        await device.set_led(LedBrightness[args.value.upper()])
        _print_led(await device.led())
    return 0


async def _standby(args: argparse.Namespace, _interrupt: _Interrupt) -> int:
    async with await _find(args) as device:
        await device.set_standby(args.seconds)
        _print_standby(await device.standby())
    return 0


async def _adjust(args: argparse.Namespace, interrupt: _Interrupt) -> int:
    async with await _find(args) as device:
        adjustment = await device.adjustment()
        print(f"Current offset:  {adjustment.offset:.9g} g/cm^3")
        print(f"Current gain:    {adjustment.gain:.9g}")
        _flush_output()
        if not args.yes and not interrupt.confirm(
            f"Write the offset {args.offset:.9g} g/cm^3 with a gain of 1?"
        ):
            return 1
        await device.write_adjustment(args.offset)
    print("The offset has been written.")
    return 0


async def _reset(args: argparse.Namespace, interrupt: _Interrupt) -> int:
    if not args.yes and not interrupt.confirm(
        "Reset the device to factory settings? The zero adjustment is lost."
    ):
        return 1
    async with await _find(args) as device:
        await device.factory_reset()
    print("The factory settings have been restored.")
    return 0


def _number(check: Callable[[float], object]) -> Callable[[str], float]:
    def parse(text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid value {text!r}: not a number") from None
        try:
            check(value)
        except ValueError as error:
            raise argparse.ArgumentTypeError(f"invalid value {text!r}: {error}") from None
        return value

    return parse


def _timeout_option(text: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--timeout", type=_number(check_timeout), metavar="SECONDS", help=text)
    return parser


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="opendensity",
        description="Tool for the EasyDens Gen. 2 density meter.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"opendensity {__version__}")
    commands = parser.add_subparsers(metavar="COMMAND", required=True)

    search = _timeout_option("search time in seconds, default 20")
    common = argparse.ArgumentParser(add_help=False, parents=[search])
    common.add_argument("--serial", help="serial number of the device")

    confirmation = argparse.ArgumentParser(add_help=False)
    confirmation.add_argument(
        "-y", "--yes", action="store_true", help="suppress the confirmation prompt"
    )

    def add(
        name: str,
        run: Callable[[argparse.Namespace, _Interrupt], Coroutine[Any, Any, int]],
        text: str,
        *parents: argparse.ArgumentParser,
    ) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=text, description=text, parents=list(parents))
        command.set_defaults(run=run)
        return command

    duration = _timeout_option("scan duration in seconds, default 10")
    add("scan", _scan, "list the devices in range", duration)
    measure = add("measure", _measure, "perform a measurement", common)
    mode = measure.add_mutually_exclusive_group()
    mode.add_argument("--precise", action="store_true", help="wait for stable readings")
    mode.add_argument(
        "--continuous",
        nargs="?",
        type=_number(check_max_duration),
        const=math.inf,
        metavar="SECONDS",
        help="output every reading as CSV for SECONDS, or without a value until interrupted "
        "with Ctrl+C",
    )
    measure.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        help="with --continuous, write the values to FILE in UTF-8, replacing it, instead of "
        "standard output",
    )
    measure.set_defaults(usage_error=measure.error)
    add("settings", _settings, "show the settings and the battery charge", common)
    led = add("led", _led, "set the LED brightness", common)
    levels = [level.name.lower() for level in LedBrightness]
    led.add_argument("value", choices=levels, help="brightness of the LED")
    standby = add("standby", _standby, "set the standby time", common)
    standby.add_argument("seconds", type=int, choices=STANDBY_TIMES, help="standby time in seconds")
    text = "write the offset of the zero adjustment"
    adjust = add("adjust", _adjust, text, common, confirmation)
    adjust.add_argument(
        "--offset",
        type=_number(check_offset),
        required=True,
        metavar="VALUE",
        help="offset in g/cm^3 that replaces the stored one, 0 being the factory value; "
        "negative values as --offset=VALUE",
    )
    add("reset", _reset, "reset the device to factory settings", common, confirmation)
    return parser


def _describe(error: BaseException) -> str:
    if isinstance(error, OpenDensityError):
        return str(error)
    if isinstance(error, BleakBluetoothNotAvailableError):
        return _UNAVAILABLE.get(error.reason, _UNAVAILABLE_UNKNOWN)
    if isinstance(error, BleakDeviceNotFoundError):
        return "The device is no longer available. Check that it is switched on and try again."
    if isinstance(error, BleakError):
        return (
            "A Bluetooth operation failed. Check that Bluetooth is turned on and that the device "
            "is switched on and in range, then try again."
        )
    if isinstance(error, (FileNotFoundError, ConnectionError, EOFError)):
        return (
            "The Bluetooth service of the system cannot be reached. Check that it is installed "
            "and running."
        )
    if isinstance(error, TimeoutError):
        return "Bluetooth did not respond in time. Try again."
    if isinstance(error, PermissionError):
        return "The operating system denied access. Check the Bluetooth permissions."
    if isinstance(error, OSError) and error.strerror:
        return f"The operating system reported a problem: {error.strerror}."
    return "The operating system reported a problem. Try again."


async def _execute(args: argparse.Namespace) -> int:
    interrupt = _Interrupt()
    with interrupt:
        try:
            status: int = await args.run(args, interrupt)
        except asyncio.CancelledError:
            if interrupt.status is None:
                raise
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()
            return interrupt.status
        except _EXPECTED:
            # Failures caused by the interruption are not reported.
            if interrupt.status is None:
                raise
            return interrupt.status
    return status if interrupt.status is None else interrupt.status


def _match_console_encoding() -> None:
    """Encode redirected output in the console code page on Windows.

    Python encodes redirected output in the ANSI code page, whereas PowerShell and cmd decode it
    with the code page of the console. PYTHONIOENCODING and PYTHONUTF8 take precedence.
    """
    if sys.platform != "win32" or {"PYTHONIOENCODING", "PYTHONUTF8"} & os.environ.keys():
        return
    code_page = ctypes.windll.kernel32.GetConsoleOutputCP()
    if not code_page:  # No console is attached.
        return
    # Streams substituted by a caller of main() remain unchanged.
    for stream, original in ((sys.stdout, sys.__stdout__), (sys.stderr, sys.__stderr__)):
        if stream is original and isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding=f"cp{code_page}", errors="replace")


def _flush_output() -> None:
    # Standard output is absent if the program was started without it.
    if sys.stdout is not None:
        sys.stdout.flush()


def _discard_output() -> None:
    # Prevent a second failure when the interpreter flushes standard output on exit.
    with contextlib.suppress(OSError, ValueError):
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line interface and return the exit status.

    Args:
        argv: Arguments without the program name. Defaults to the arguments of the process.

    Returns:
        0 on success, 1 on an expected failure or a declined confirmation, 2 on invalid usage, 130
        after Ctrl+C and 143 after SIGTERM.

    """
    _match_console_encoding()
    try:
        args = _parser().parse_args(argv)
        # argparse cannot express that an option requires another option.
        if args.run is _measure and args.output is not None and args.continuous is None:
            args.usage_error("argument -o/--output: only allowed with argument --continuous")
    except SystemExit as error:
        # The text of --help and --version is still buffered at this point.
        try:
            _flush_output()
        except OSError as failure:
            _discard_output()
            print(f"opendensity: error: {_describe(failure)}", file=sys.stderr)
            return 1
        return error.code if isinstance(error.code, int) else 2
    try:
        status = asyncio.run(_execute(args))
        # A failure to write buffered output is reported like any other failure.
        _flush_output()
        return status
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    except BrokenPipeError:
        _discard_output()
        print(
            "opendensity: error: The output was closed before all data was written.",
            file=sys.stderr,
        )
        return 1
    except _EXPECTED as error:
        try:
            _flush_output()
        except (OSError, ValueError):
            _discard_output()
        print(f"opendensity: error: {_describe(error)}", file=sys.stderr)
        return 1
