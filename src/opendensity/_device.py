# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Device class with its measurement and setting operations."""

from __future__ import annotations

import asyncio
import contextlib
import math
import struct
from collections.abc import AsyncGenerator, Callable
from typing import Self

from bleak.backends.device import BLEDevice

from opendensity import _protocol as protocol
from opendensity._measurement import Measurement
from opendensity._models import Adjustment, LedBrightness, MeasurementResult, Reading
from opendensity._session import Session
from opendensity.exceptions import (
    AdjustmentMismatchError,
    ConnectionLostError,
    OpenDensityError,
    ProtocolError,
)
from opendensity.modes import FastMode, MeasurementMode
from opendensity.streams import MAX_DURATION, check_max_duration, read_result

STANDBY_TIMES = (60, 300, 600)

# The device does not start a measurement that is requested immediately after Stop Measurement.
_RESTART_SECONDS = 0.5


def check_offset(offset: float) -> None:
    try:
        finite = math.isfinite(offset)
        struct.pack("<f", offset)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError("the offset must be a finite number in single precision")


def _adjustment(reply: bytes) -> Adjustment:
    offset, gain = struct.unpack_from("<ff", reply, 2)
    return Adjustment(offset=offset, gain=gain)


async def _await_stop(stop: asyncio.Task[None] | None) -> None:
    # The stop command is transmitted even if the caller is cancelled.
    if stop is not None:
        await asyncio.shield(stop)


_FAST_MODE = FastMode()


class Device:
    """EasyDens density meter.

    Instances are returned by find() and scan(). The connection is established on entry to an async
    with block and is closed on exit; exit also stops an active measurement. The block cannot be
    entered again while it is active, being entered or being left. One connection attempt is made.
    Its duration can be limited by cancelling the call, and a failed attempt can be repeated. All
    methods other than the connection require a connected device. They raise ConnectionLostError if
    the device is not connected or if the connection is lost while they are pending.

    At most one measurement is active per object. measure(), measure_continuously(),
    write_adjustment() and the exit from the block terminate an active measurement. Its caller
    receives the readings already formed and then OpenDensityError. The other methods do not
    terminate a measurement.

    A command is transmitted after the reply to the preceding command has been received, or after 2
    s without a reply. A setting is neither read nor written if the call is cancelled before the
    command is transmitted. Replies are not subject to a time limit. A call whose reply or measured
    values are not received remains pending until it is cancelled, unless a limit is stated for the
    method.

    Args:
        device: Bluetooth device or address.
        name: Advertised local name, which is the serial number.

    Attributes:
        address: Bluetooth device address. On macOS, a UUID assigned by the system.
        serial: Serial number. Before the first connection, the advertised name, which can be None.
        firmware: Firmware version as stated by the manufacturer, which is the Software Revision
            String of the device. It is read on connection. None if the host system does not expose
            it.
        battery: Battery charge in percent. It is read on connection and updated when the device
            reports a change. The value read on connection can be 100 although the charge is lower.
            None if the host system does not expose it.

    """

    address: str
    serial: str | None
    firmware: str | None
    battery: int | None

    def __init__(self, device: BLEDevice | str, name: str | None = None) -> None:
        """Create the object without establishing a connection."""
        self._target = device
        self.address = device if isinstance(device, str) else device.address
        self.serial = name
        self.firmware = None
        self.battery = None
        self._session: Session | None = None
        # Set while the connection is being established or closed.
        self._busy = False
        self._active: Measurement | None = None
        self._stop: asyncio.Task[None] | None = None
        self._stopped_at = -math.inf

    def __repr__(self) -> str:
        """Return the address and the serial number."""
        return f"Device(address={self.address!r}, serial={self.serial!r})"

    async def __aenter__(self) -> Self:
        """Establish the connection.

        Raises:
            ConnectionFailedError: The connection attempt failed.

        """
        if self._session is not None or self._busy:
            raise RuntimeError(
                "the device is still in use; leave its async with block before entering it again"
            )
        session = Session(
            self._target,
            self._on_temperature,
            self._on_density,
            self._on_battery,
            self._on_lost,
        )
        self._busy = True
        try:
            await session.open()
            self._session = session
        finally:
            self._busy = False
        self.serial = session.serial
        self.firmware = session.firmware
        self.battery = session.battery
        return self

    async def __aexit__(self, *_: object) -> None:
        """Stop an active measurement and close the connection."""
        session = self._session
        if session is None:
            return
        self._terminate()
        self._session = None
        self._busy = True
        try:
            await session.close()
        finally:
            self._busy = False

    def _connected(self) -> Session:
        if self._session is None:
            raise ConnectionLostError("The device is not connected. Use it in an async with block.")
        return self._session

    def _on_battery(self, percent: int) -> None:
        self.battery = percent

    def _on_temperature(self, value: bytes) -> None:
        self._on_value(value, Measurement.add_temperature)

    def _on_density(self, value: bytes) -> None:
        self._on_value(value, Measurement.add_density)

    def _on_value(self, value: bytes, add: Callable[[Measurement, float], None]) -> None:
        measurement = self._active
        if measurement is None or not measurement.receiving:
            return
        try:
            number = protocol.decode_value(measurement.session.key, value)
        except ProtocolError as error:
            measurement.fail(error)
            self._submit_stop(measurement)
            return
        add(measurement, number)

    def _on_lost(self, session: Session) -> None:
        measurement = self._active
        if measurement is not None and measurement.session is session:
            measurement.stop_required = False
            measurement.fail(
                ConnectionLostError(
                    "The connection to the device was lost. Check that the device is switched "
                    "on and in range, then try again."
                )
            )

    def _submit_stop(self, measurement: Measurement) -> asyncio.Task[None] | None:
        """Queue Stop Measurement once for a started measurement."""
        if not measurement.stop_required:
            return None
        measurement.stop_required = False
        self._stop, _ = measurement.session.submit(protocol.Command.STOP_MEASUREMENT)
        self._stop.add_done_callback(self._note_stop)
        return self._stop

    def _note_stop(self, task: asyncio.Task[None]) -> None:
        self._stopped_at = asyncio.get_running_loop().time()
        if self._stop is task:
            self._stop = None

    def _terminate(self) -> asyncio.Task[None] | None:
        """Terminate the active measurement in favour of another operation.

        The stop command is queued before the method returns and therefore precedes every later
        command.
        """
        measurement, self._active = self._active, None
        if measurement is None:
            return None
        measurement.fail(OpenDensityError("The measurement was terminated by another operation."))
        return self._submit_stop(measurement)

    async def _finish(self, measurement: Measurement) -> None:
        if self._active is measurement:
            self._active = None
        await _await_stop(self._submit_stop(measurement))

    async def _transmit_start(self, measurement: Measurement) -> asyncio.Future[bytes]:
        loop = asyncio.get_running_loop()
        while True:
            measurement.check()
            # The task can be completed before _note_stop() has been called.
            if self._stop is not None:
                await asyncio.wait({self._stop})
                continue
            delay = self._stopped_at + _RESTART_SECONDS - loop.time()
            if delay <= 0:
                break
            await asyncio.sleep(delay)

        measurement.stop_required = True
        task, reply = measurement.session.submit(
            protocol.Command.START_MEASUREMENT, b"\x00", measurement.receive
        )
        await asyncio.shield(task)
        return reply

    async def _start(self, measurement: Measurement) -> None:
        await measurement.confirm(await self._transmit_start(measurement))

    async def measure(
        self, mode: MeasurementMode = _FAST_MODE, max_duration: float | None = MAX_DURATION
    ) -> MeasurementResult:
        """Measure the sample in the measuring cell and return the result.

        The measurement continues until the mode yields a result. The default, FastMode(), returns
        the first reading, which is formed when a temperature and a valid density have been
        received; no stability criterion is applied. PreciseMode() requires that the readings of at
        least the last 10 s, and at least five readings, differ by at most 0.001 g/cm³ and 0.2 °C.

        Args:
            mode: Measurement mode, see opendensity.modes.
            max_duration: Maximum duration of the measurement in seconds, or None for no limit.

        Returns:
            The result of the mode and the readings on which it is based.

        Raises:
            MeasurementError: The device did not start the measurement, or the mode yielded no
                result within the maximum duration, including the case that no reading was formed.
            ValueError: The maximum duration is not greater than 0.
            OpenDensityError: The measurement was terminated by another operation.
            ConnectionLostError: The connection was lost.
            ProtocolError: Data received from the device cannot be interpreted.
            CommandError: The device rejected the start command.

        """
        check_max_duration(max_duration)
        async with _Claim(self) as measurement:
            return await read_result(self._started_stream(measurement), mode, max_duration)

    async def _started_stream(self, measurement: Measurement) -> AsyncGenerator[Reading, None]:
        await self._start(measurement)
        while True:
            yield await measurement.next()

    async def measure_continuously(self) -> AsyncGenerator[Reading, None]:
        """Perform a continuous measurement and yield every reading.

        The measurement starts with the first iteration and yields readings until the loop is left.
        No reading is discarded if the consumer is slow. After a
        break, the measurement is stopped when the interpreter finalises the generator, at the
        latest before the next measurement or on disconnection. Wrapping the generator in
        contextlib.aclosing() stops the measurement at a defined point.

        Yields:
            The readings.

        Raises:
            MeasurementError: The device did not start the measurement.
            OpenDensityError: The measurement was terminated by another operation.
            ConnectionLostError: The connection was lost.
            ProtocolError: Data received from the device cannot be interpreted.
            CommandError: The device rejected the start command.

        """
        # A class-based context manager is used, because a generator-based one could be finalised
        # independently.
        async with _Claim(self) as measurement:
            await self._start(measurement)
            while True:
                yield await measurement.next()

    async def write_adjustment(self, offset: float) -> None:
        """Write the offset of the zero adjustment with a gain of 1.0.

        The method changes the calibration stored in the device. The device adds the offset to every
        measured density. The stored values are read back after writing. An active measurement is
        terminated.

        Args:
            offset: Offset in g/cm³ that replaces the stored offset. The factory value is 0.0.

        Raises:
            ValueError: The offset is not a finite number in single precision.
            AdjustmentMismatchError: The offset or gain read back differs from the written value.
            CommandError: The device did not execute a command.
            ConnectionLostError: The connection was lost.
            ProtocolError: The reply of the device cannot be interpreted.

        """
        check_offset(offset)
        session = self._connected()
        await _await_stop(self._terminate())
        parameters = struct.pack("<ff", offset, 1.0)
        # Both commands are queued together; no other command can change the values between writing
        # and reading.
        _, reply = await session.requests(
            (protocol.Command.WRITE_ADJUSTMENT, 2, parameters),
            (protocol.Command.READ_ADJUSTMENT, 10, b""),
        )
        stored = _adjustment(reply)
        if (stored.offset, stored.gain) != struct.unpack("<ff", parameters):
            raise AdjustmentMismatchError(
                "The device did not return the offset that was written. Check the settings and "
                "reset the device to factory settings if necessary."
            )

    async def led(self) -> int:
        """Return the LED brightness as a number.

        The number equals a member of LedBrightness unless other software has written another value.

        Raises:
            CommandError: The device did not execute the command.
            ConnectionLostError: The connection was lost.
            ProtocolError: The reply of the device cannot be interpreted.

        """
        return (await self._connected().request(protocol.Command.READ_LED, 3))[2]

    async def set_led(self, value: LedBrightness) -> None:
        """Set the LED brightness.

        Args:
            value: Brightness level.

        Raises:
            ValueError: The value is not one of the permitted values.
            CommandError: The device did not execute the command.
            ConnectionLostError: The connection was lost.
            ProtocolError: The reply of the device cannot be interpreted.

        """
        try:
            parameters = bytes([LedBrightness(value)])
        except ValueError:
            raise ValueError("the LED brightness must be a LedBrightness level") from None
        await self._connected().request(protocol.Command.SET_LED, 2, parameters)

    async def standby(self) -> int:
        """Return the standby time in seconds.

        Raises:
            CommandError: The device did not execute the command.
            ConnectionLostError: The connection was lost.
            ProtocolError: The reply of the device cannot be interpreted.

        """
        reply = await self._connected().request(protocol.Command.READ_STANDBY, 4)
        return int.from_bytes(reply[2:4], "little")

    async def set_standby(self, seconds: int) -> None:
        """Set the standby time.

        Args:
            seconds: 60, 300 or 600.

        Raises:
            ValueError: The value is not one of the permitted values.
            CommandError: The device did not execute the command.
            ConnectionLostError: The connection was lost.
            ProtocolError: The reply of the device cannot be interpreted.

        """
        if seconds not in STANDBY_TIMES:
            raise ValueError("the standby time must be 60, 300 or 600 seconds")
        parameters = int(seconds).to_bytes(2, "little")
        await self._connected().request(protocol.Command.SET_STANDBY, 2, parameters)

    async def adjustment(self) -> Adjustment:
        """Return the offset and the gain of the zero adjustment stored in the device.

        Raises:
            CommandError: The device did not execute the command.
            ConnectionLostError: The connection was lost.
            ProtocolError: The reply of the device cannot be interpreted.

        """
        return _adjustment(await self._connected().request(protocol.Command.READ_ADJUSTMENT, 10))

    async def factory_reset(self) -> None:
        """Reset the device to factory settings without confirmation.

        The offset of the zero adjustment is set to 0.0 and the gain to 1.0; a previous adjustment
        is therefore lost. The LED brightness and the standby time remain unchanged, and the
        connection is maintained.

        Raises:
            CommandError: The device did not execute the command.
            ConnectionLostError: The connection was lost.
            ProtocolError: The reply of the device cannot be interpreted.

        """
        await self._connected().request(protocol.Command.FACTORY_RESET, 2)


class _Claim:
    """Context in which a new measurement is the active one; it is stopped on exit."""

    def __init__(self, device: Device) -> None:
        self._device = device
        self._measurement: Measurement | None = None

    async def __aenter__(self) -> Measurement:
        session = self._device._connected()
        stop = self._device._terminate()
        measurement = self._measurement = self._device._active = Measurement(session)
        await _await_stop(stop)
        return measurement

    async def __aexit__(self, *_: object) -> None:
        if self._measurement is None:
            return
        # A failure of the stop command does not replace an obtained result or the exception that
        # ended the block. A lost connection is reported by the next operation.
        with contextlib.suppress(Exception):
            await self._device._finish(self._measurement)
