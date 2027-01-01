# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Command-line interface."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import ctypes
import errno
import io
import itertools
import math
import os
import re
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from bleak.exc import (
    BleakBluetoothNotAvailableError,
    BleakBluetoothNotAvailableReason,
    BleakDBusError,
    BleakDeviceNotFoundError,
    BleakError,
)

import opendensity
from fake import FakeDevice, FakeScanner, constant, run
from opendensity import cli

READ_LED, READ_STANDBY, READ, WRITE, RESET = 0x0F, 0x10, 0x11, 0x08, 0x0A
START, STOP = 0x01, 0x02
Reason = BleakBluetoothNotAvailableReason
TIMESTAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d"
HEADER = "Time,Temperature (°C),Density (g/cm^3)"

VALUES = """\
Temperature:  23.7 °C
Density:      1.0416 g/cm^3
"""


@pytest.fixture(autouse=True)
def virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "run", run)


def answer(monkeypatch: pytest.MonkeyPatch, reply: str | BaseException) -> None:
    def fake_input() -> str:
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(builtins, "input", fake_input)


def values(output: str) -> list[str]:
    """Return the output lines of a single measurement except the time."""
    time, *lines = output.splitlines()
    assert re.fullmatch(f"Time:         {TIMESTAMP}", time)
    return lines


def test_measure(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["measure"]) == 0
    assert values(capsys.readouterr().out) == VALUES.splitlines()
    assert not easydens.connected


def test_measure_with_options(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    # The first density is outside every stable window; only the precise mode excludes it.
    easydens.samples = lambda: itertools.chain([(23.7, 0.5)], constant(23.7, 1.0416))
    arguments = ["measure", "--precise", "--serial", easydens.serial]
    assert cli.main([*arguments, "--timeout", "5"]) == 0
    assert values(capsys.readouterr().out) == VALUES.splitlines()


def test_unstable_precise_measurement(
    easydens: FakeDevice, capsys: pytest.CaptureFixture[str]
) -> None:
    easydens.samples = lambda: ((20.0, 1.0 + number / 100) for number in itertools.count())
    assert cli.main(["measure", "--precise"]) == 1
    assert "no result within 300 s" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("value", "places", "expected"),
    [
        (1.0625, 3, "1.063"),
        (-1.0625, 3, "-1.063"),
        (2.675, 2, "2.68"),
        (-0.04, 1, "0.0"),
        (-0.0, 3, "0.000"),
        (math.nan, 3, "nan"),
        (math.inf, 3, "inf"),
        (-math.inf, 3, "-inf"),
        (3.4e38, 1, "340000000000000000000000000000000000000.0"),
    ],
)
def test_rounding(value: float, places: int, expected: str) -> None:
    assert cli._format(value, places) == expected


def interrupt_after(monkeypatch: pytest.MonkeyPatch, seconds: float, signum: int) -> None:
    """Send a signal to the own process at a point in virtual time."""
    original = cli._Interrupt.__enter__

    def enter(self: cli._Interrupt) -> None:
        original(self)
        loop = asyncio.get_running_loop()
        loop.call_later(seconds, signal.raise_signal, signum)
        loop.call_later(seconds, signal.raise_signal, signum)  # A repeated signal is ignored.

    monkeypatch.setattr(cli._Interrupt, "__enter__", enter)


@pytest.mark.parametrize(("signum", "status"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_continuous_until_interrupted(
    easydens: FakeDevice,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signum: int,
    status: int,
) -> None:
    previous = signal.getsignal(signum)
    interrupt_after(monkeypatch, 6, signum)
    assert cli.main(["measure", "--continuous"]) == status
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert lines[0] == HEADER
    assert len(lines) > 3
    pattern = TIMESTAMP + r",23\.7,1\.0416"
    assert all(re.fullmatch(pattern, line) for line in lines[1:])
    assert captured.err == ""
    assert easydens.codes == [START, STOP]
    assert easydens.events[-1][1] == "disconnect"
    assert signal.getsignal(signum) == previous


def test_continuous_for_a_time(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["measure", "--continuous", "10"]) == 0
    captured = capsys.readouterr()
    # The header and one reading every 0.8 s from about 1 s.
    assert len(captured.out.splitlines()) == 13
    assert captured.err == ""
    assert easydens.codes == [START, STOP]
    assert not easydens.connected


def test_continuous_fails(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    easydens.samples = lambda: itertools.chain([(20.0, 1.0)] * 5, [(20.0, bytes(16))])
    assert cli.main(["measure", "--continuous"]) == 1
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 6
    assert captured.err.startswith("opendensity: error: ")


def test_continuous_to_file(
    easydens: FakeDevice,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    path = tmp_path / "readings.csv"
    path.write_text("previous content\n", encoding="utf-8")
    interrupt_after(monkeypatch, 6, signal.SIGINT)
    assert cli.main(["measure", "--continuous", "--output", str(path)]) == 130
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER
    assert len(lines) > 3
    assert lines[1].endswith(",23.7,1.0416")
    assert capsys.readouterr() == ("", "")


def test_continuous_to_file_that_cannot_be_written(
    easydens: FakeDevice, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert (
        cli.main(["measure", "--continuous", "-o", str(tmp_path / "missing" / "readings.csv")]) == 1
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot be written" in captured.err
    assert not easydens.connected


@pytest.mark.parametrize(
    "options",
    [
        ["--continuous", "--precise"],
        ["-o", "readings.csv"],
        ["--precise", "-o", "x"],
        ["--continuous", "0"],
        ["--continuous", "-1"],
        ["--continuous", "x"],
    ],
)
def test_invalid_combination_of_measurement_options(
    easydens: FakeDevice, capsys: pytest.CaptureFixture[str], options: list[str]
) -> None:
    assert cli.main(["measure", *options]) == 2
    assert "opendensity measure: error: " in capsys.readouterr().err
    assert not easydens.connected


@pytest.mark.parametrize(
    ("variables", "code_page", "expected"),
    [
        ({}, 850, b"\xf8C"),
        ({}, 0, b"\xb0C"),
        ({"PYTHONUTF8": "1"}, 850, b"\xb0C"),
    ],
)
def test_encoding_of_redirected_output_on_windows(
    monkeypatch: pytest.MonkeyPatch,
    variables: dict[str, str],
    code_page: int,
    expected: bytes,
) -> None:
    kernel32 = SimpleNamespace(GetConsoleOutputCP=lambda: code_page)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252")
    for name in ("stdout", "stderr", "__stdout__", "__stderr__"):
        monkeypatch.setattr(sys, name, stream)
    cli._match_console_encoding()
    stream.write("\N{DEGREE SIGN}C")
    stream.flush()
    assert buffer.getvalue() == expected


@pytest.mark.parametrize("seconds", [0.05, 0.5])
def test_interrupted_measurement(
    easydens: FakeDevice, monkeypatch: pytest.MonkeyPatch, seconds: float
) -> None:
    interrupt_after(monkeypatch, seconds, signal.SIGINT)
    assert cli.main(["measure", "--precise"]) == 130
    assert not easydens.connected
    assert easydens.codes.count(STOP) == easydens.codes.count(START)


def test_interrupt_during_the_disconnection(
    easydens: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    easydens.disconnect_delay = 10.0
    interrupt_after(monkeypatch, 8, signal.SIGINT)
    assert cli.main(["measure"]) == 130
    assert not easydens.connected


def test_scan(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["scan"]) == 0
    assert capsys.readouterr().out == "12345678  AA:BB:CC:DD:EE:FF\n"
    FakeScanner.found = []
    assert cli.main(["scan", "--timeout", "1"]) == 0
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("No device found. Check that it is switched on")


def test_settings(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    easydens.offset = -0.00012
    assert cli.main(["settings"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "LED brightness:  medium (50)",
        "Standby time:    300 s",
        "Offset:          -0.000119999997 g/cm^3",
        "Gain:            1",
        "Battery:         93 %",
    ]


def test_settings_without_battery(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    easydens.failures = {"battery"}
    easydens.led = 0
    assert cli.main(["settings"]) == 0
    out = capsys.readouterr().out
    assert "LED brightness:  0\n" in out
    assert "Battery:         unknown" in out


@pytest.mark.parametrize(
    ("brightness", "shown"),
    [(0, "0"), (10, "low (10)"), (49, "49"), (50, "medium (50)"), (99, "high (99)")],
)
def test_led_level(
    easydens: FakeDevice, capsys: pytest.CaptureFixture[str], brightness: int, shown: str
) -> None:
    easydens.led = brightness
    assert cli.main(["settings"]) == 0
    assert f"LED brightness:  {shown}\n" in capsys.readouterr().out


def test_led_and_standby(easydens: FakeDevice, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["led", "high"]) == 0
    assert cli.main(["standby", "600"]) == 0
    assert (easydens.led, easydens.standby) == (99, 600)
    assert capsys.readouterr().out == "LED brightness:  high (99)\nStandby time:    600 s\n"


def test_negative_offsets_are_accepted(easydens: FakeDevice) -> None:
    assert cli.main(["adjust", "--offset=-1.23456788e-05", "-y"]) == 0
    assert easydens.offset == pytest.approx(-1.23456788e-05)
    assert cli.main(["adjust", "--offset", "-0.001", "-y"]) == 0
    assert easydens.offset == pytest.approx(-0.001)


@pytest.mark.parametrize("reply", ["y", " YES "])
def test_adjust(
    easydens: FakeDevice,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reply: str,
) -> None:
    easydens.offset, easydens.gain = 0.5, 2.0
    answer(monkeypatch, reply)
    assert cli.main(["adjust", "--offset", "0.25"]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "Current offset:  0.5 g/cm^3",
        "Current gain:    2",
        "The offset has been written.",
    ]
    assert "[y/N]" in captured.err
    assert (easydens.offset, easydens.gain) == (0.25, 1.0)
    assert easydens.codes == [READ, WRITE, READ]


@pytest.mark.parametrize("yes", [[], ["-y"]])
def test_interrupt_before_writing(
    easydens: FakeDevice, monkeypatch: pytest.MonkeyPatch, yes: list[str]
) -> None:
    original = opendensity.Device.adjustment

    async def interrupted(device: opendensity.Device) -> opendensity.Adjustment:
        adjustment = await original(device)
        signal.raise_signal(signal.SIGINT)
        return adjustment

    monkeypatch.setattr(opendensity.Device, "adjustment", interrupted)
    asked: list[None] = []

    def fake_input() -> str:
        asked.append(None)
        return "y"

    monkeypatch.setattr(builtins, "input", fake_input)
    assert cli.main(["adjust", "--offset=0.1", *yes]) == 130
    assert not asked
    assert WRITE not in easydens.codes


@pytest.mark.parametrize("arguments", [["measure"], ["settings"], ["--version"]])
def test_output_cannot_be_written(
    easydens: FakeDevice,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
) -> None:
    class Full(io.RawIOBase):
        def writable(self) -> bool:
            return True

        def fileno(self) -> int:
            return 1

        def write(self, data: object) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

    discarded: list[tuple[int, ...]] = []
    monkeypatch.setattr(os, "dup2", lambda *arguments: discarded.append(arguments))
    stream = io.TextIOWrapper(io.BufferedWriter(Full()))
    monkeypatch.setattr(sys, "stdout", stream)
    status = cli.main(arguments)
    with contextlib.suppress(OSError):
        stream.close()
    assert status == 1
    assert capsys.readouterr().err == (
        "opendensity: error: The operating system reported a problem: No space left on device.\n"
    )
    # The redirection prevents a second failure when the interpreter flushes on exit.
    assert discarded


@pytest.mark.parametrize("arguments", [["adjust", "--offset=0.1"], ["reset"]])
@pytest.mark.parametrize("reply", ["", "n", EOFError()])
def test_declined_confirmation(
    easydens: FakeDevice,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    reply: str | BaseException,
) -> None:
    answer(monkeypatch, reply)
    assert cli.main(arguments) == 1
    assert "Aborted." in capsys.readouterr().err
    assert not {START, WRITE, RESET} & set(easydens.codes)
    assert not easydens.connected


@pytest.mark.parametrize("arguments", [["reset"], ["adjust", "--offset=0.1"]])
def test_interrupt_at_the_prompt(
    easydens: FakeDevice, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    def interrupted_input() -> str:
        signal.raise_signal(signal.SIGINT)
        return "y"

    monkeypatch.setattr(builtins, "input", interrupted_input)
    assert cli.main(arguments) == 130
    assert not {WRITE, RESET} & set(easydens.codes)
    assert not easydens.connected


def test_reset(
    easydens: FakeDevice, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    easydens.offset = 0.1
    answer(monkeypatch, "y")
    assert cli.main(["reset"]) == 0
    assert cli.main(["reset", "-y"]) == 0
    assert easydens.offset == 0.0
    assert capsys.readouterr().out.count("restored") == 2


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["unknown"],
        ["measure", "--timeout", "0"],
        ["measure", "--timeout", "nan"],
        ["scan", "--timeout", "inf"],
        ["scan", "--serial", "1"],
        ["led", "off"],
        ["standby", "120"],
        ["adjust", "--offset", "nan"],
        ["adjust", "--offset", "1e39"],
        ["adjust"],
    ],
)
def test_invalid_usage(
    easydens: FakeDevice, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    assert cli.main(arguments) == 2
    assert "usage:" in capsys.readouterr().err
    assert easydens.events == []


@pytest.mark.parametrize("option", ["-V", "--version"])
def test_version(capsys: pytest.CaptureFixture[str], option: str) -> None:
    assert cli.main([option]) == 0
    assert capsys.readouterr().out == f"opendensity {opendensity.__version__}\n"


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (lambda device: device.failures.add("connect"), "The connection to the device failed."),
        (
            lambda device: device.errors.update(connect=EOFError()),
            "The connection to the device failed.",
        ),
        (lambda device: setattr(FakeScanner, "found", []), "No EasyDens was found within 20 s."),
    ],
)
def test_expected_failure(
    easydens: FakeDevice,
    capsys: pytest.CaptureFixture[str],
    break_it: Callable[[FakeDevice], None],
    message: str,
) -> None:
    break_it(easydens)
    assert cli.main(["measure"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"opendensity: error: {message}")


def unavailable(reason: BleakBluetoothNotAvailableReason) -> BleakBluetoothNotAvailableError:
    return BleakBluetoothNotAvailableError("No powered Bluetooth adapters found.", reason)


@pytest.mark.parametrize("command", ["scan", "measure"])
@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (unavailable(Reason.NO_BLUETOOTH), "No Bluetooth adapter was found."),
        (unavailable(Reason.NO_BLE_CENTRAL_ROLE), "The Bluetooth adapter cannot connect"),
        (unavailable(Reason.POWERED_OFF), "Bluetooth is turned off. Turn it on and try again."),
        (unavailable(Reason.DENIED_BY_USER), "Access to Bluetooth was denied. Allow"),
        (unavailable(Reason.DENIED_BY_SYSTEM), "The system does not allow the use of Bluetooth."),
        (unavailable(Reason.DENIED_BY_UNKNOWN), "Access to Bluetooth was denied. Check"),
        (unavailable(Reason.UNKNOWN), "Bluetooth is not available."),
        (BleakDeviceNotFoundError("id", "device 'dev_1' not found"), "The device is no longer"),
        (BleakDBusError("org.bluez.Error.Failed", ["le-abort"]), "A Bluetooth operation failed."),
        (BleakError("failed to discover services"), "A Bluetooth operation failed."),
        (FileNotFoundError(2, "No such file or directory"), "The Bluetooth service of the system"),
        (ConnectionRefusedError(111, "Connection refused"), "The Bluetooth service of the system"),
        (EOFError(), "The Bluetooth service of the system"),
        (TimeoutError(), "Bluetooth did not respond in time."),
        (PermissionError(13, "Permission denied"), "The operating system denied access."),
        (OSError(28, "No space left on device"), "The operating system reported a problem: No"),
        (OSError(), "The operating system reported a problem. Try again."),
    ],
)
def test_failure_of_bluetooth_or_system(
    capsys: pytest.CaptureFixture[str], command: str, failure: Exception, message: str
) -> None:
    FakeScanner.error = failure
    assert cli.main([command]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(f"opendensity: error: {message}")
    assert_readable(captured.err)


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(),
        EOFError(),
        BleakError("failed to discover services, device disconnected"),
        BleakDBusError("org.bluez.Error.Failed", ["le-connection-abort-by-local"]),
    ],
)
def test_failed_connection_is_described_in_words(
    easydens: FakeDevice, capsys: pytest.CaptureFixture[str], failure: Exception
) -> None:
    easydens.errors["connect"] = failure
    assert cli.main(["settings"]) == 1
    error = capsys.readouterr().err
    assert error.startswith("opendensity: error: The connection to the device failed. Check that")
    assert_readable(error)


def assert_readable(output: str) -> None:
    """Assert that a message is a single line of sentences without technical artefacts."""
    message = output.removeprefix("opendensity: error: ")
    assert message.endswith(".\n")
    assert message.count("\n") == 1
    assert not re.search(r"Error|Errno|org\.|le-|[<>{}\[\]]|\('", message)


def test_value_that_is_not_a_number(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["scan", "--timeout", "soon"]) == 2
    assert "invalid value 'soon': not a number" in capsys.readouterr().err


def test_unexpected_failures_are_not_caught() -> None:
    FakeScanner.error = KeyError("defect")
    with pytest.raises(KeyError):
        cli.main(["scan"])


def test_closed_output(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def closed(*_: object, **__: object) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(cli, "_print_result", closed)
    monkeypatch.setattr(os, "dup2", lambda *_: None)
    assert cli.main(["measure"]) == 1
    assert (
        capsys.readouterr().err
        == "opendensity: error: The output was closed before all data was written.\n"
    )


def test_module_invocation() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "opendensity", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == f"opendensity {opendensity.__version__}\n"


def test_without_standard_output(easydens: FakeDevice, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    assert cli.main(["led", "low"]) == 0
    assert easydens.led == 10


def test_continuous_measurement_without_readings(
    easydens: FakeDevice, capsys: pytest.CaptureFixture[str]
) -> None:
    easydens.first_delay = 1000
    assert cli.main(["measure", "--continuous", "30"]) == 1
    captured = capsys.readouterr()
    assert captured.out == f"{HEADER}\n"
    assert captured.err.startswith("opendensity: error: No reading was obtained within 30 s.")
    assert easydens.codes == [START, STOP]


def test_adjust_without_standard_output(
    easydens: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    assert cli.main(["adjust", "--offset", "0.001", "-y"]) == 0
    assert easydens.offset == pytest.approx(0.001)


@pytest.mark.parametrize("stream", ["stdin", "stdout"])
def test_confirmation_without_a_standard_stream(
    easydens: FakeDevice,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    stream: str,
) -> None:
    monkeypatch.setattr(sys, stream, None)
    assert cli.main(["reset"]) == 1
    assert capsys.readouterr().err.endswith("Aborted.\n")
    assert not easydens.commands
