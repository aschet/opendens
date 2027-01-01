# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Bluetooth connection to one device: establishment, commands, replies and notifications."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from functools import partial
from typing import Any, TypeVar, cast

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.exc import BleakBluetoothNotAvailableError

from opendensity import _protocol as protocol
from opendensity.exceptions import (
    ConnectionFailedError,
    ConnectionLostError,
    OpenDensityError,
    ProtocolError,
)

_T = TypeVar("_T")

# Delay between enabling the notifications and the first command.
_SETTLE_SECONDS = 0.1
# Time after which the next command is written although a reply is outstanding.
_REPLY_SECONDS = 2.0

_CHECK_DEVICE = "Check that the device is switched on and in range, then try again."
_LOST = f"The connection to the device was lost. {_CHECK_DEVICE}"


def _retrieve(future: asyncio.Future[Any]) -> None:
    # Mark the exception of a write or reply that is no longer awaited as retrieved.
    if not future.cancelled():
        future.exception()


async def _outcome(future: asyncio.Future[_T]) -> _T:
    """Await a future that is not cancelled together with the caller.

    In contrast to asyncio.shield(), a later failure of the future is not reported.
    """
    await asyncio.wait({future})
    return future.result()


class Session:
    """Connection to one device.

    Args:
        target: Device or address to connect to.
        on_temperature: Receives each value notified on the Temperature characteristic.
        on_density: Receives each value notified on the Density characteristic.
        on_battery: Receives each charge notified on the Battery Level characteristic.
        on_lost: Called once if the connection is lost.

    """

    def __init__(
        self,
        target: BLEDevice | str,
        on_temperature: Callable[[bytes], None],
        on_density: Callable[[bytes], None],
        on_battery: Callable[[int], None],
        on_lost: Callable[[Session], None],
    ) -> None:
        self.key = b""
        self.serial = ""
        self.firmware: str | None = None
        self.battery: int | None = None
        self._on_temperature = on_temperature
        self._on_density = on_density
        self._on_battery = on_battery
        self._on_lost = on_lost
        self._client = BleakClient(target, disconnected_callback=self._disconnected)
        self._closed = False
        self._lost = False
        # Held from the writing of a command until the reply has been received.
        self._command_lock = asyncio.Lock()
        self._writes: set[asyncio.Task[None]] = set()
        self._awaited: list[tuple[int, asyncio.Future[bytes]]] = []

    async def open(self) -> None:
        """Establish the connection in the order required by the device."""
        try:
            await self._client.connect()
            serial = bytes(await self._client.read_gatt_char(protocol.SERIAL_NUMBER))
            self.key = protocol.derive_key(serial)
            self.serial = serial.decode("ascii")
            await self._read_optional_values()
            for uuid, callback in (
                (protocol.REPLY, self._reply),
                (protocol.TEMPERATURE, self._temperature),
                (protocol.DENSITY, self._density),
            ):
                await self._client.start_notify(uuid, callback)
            # The charge read on connection can be outdated. The device reports changes by
            # notification.
            with contextlib.suppress(Exception):
                await self._client.start_notify(protocol.BATTERY_LEVEL, self._battery)
            await asyncio.sleep(_SETTLE_SECONDS)
            # A loss of the connection after the last operation does not raise an exception by
            # itself.
            if self._lost:
                raise ConnectionLostError(_LOST)
        except BleakBluetoothNotAvailableError:
            await self.close()
            raise
        except Exception as error:
            await self.close()
            if isinstance(error, OpenDensityError):
                reason = str(error)
            else:
                reason = (
                    "Check that the device is switched on, in range and not connected to another "
                    "app, then try again."
                )
            raise ConnectionFailedError(f"The connection to the device failed. {reason}") from error
        except BaseException:
            await self.close()
            raise

    async def _read_optional_values(self) -> None:
        # Host systems can withhold these services.
        with contextlib.suppress(Exception):
            # The manufacturer states the software revision as the firmware version.
            value = await self._client.read_gatt_char(protocol.SOFTWARE_REVISION)
            self.firmware = bytes(value).decode("utf-8", "replace").rstrip("\0")
        with contextlib.suppress(Exception):
            value = await self._client.read_gatt_char(protocol.BATTERY_LEVEL)
            self.battery = value[0]

    async def close(self) -> None:
        """Wait for pending writes and disconnect, even if the caller is cancelled."""
        closing = asyncio.get_running_loop().create_task(self._disconnect())
        try:
            await asyncio.shield(closing)
        except asyncio.CancelledError:
            await asyncio.wait({closing})
            raise

    async def _disconnect(self) -> None:
        if self._writes:
            await asyncio.wait(set(self._writes))
        self._closed = True
        self._fail_awaited(ConnectionLostError("The connection to the device was closed."))
        with contextlib.suppress(Exception):
            await self._client.disconnect()

    def submit(
        self,
        command: protocol.Command,
        parameters: bytes = b"",
        before_write: Callable[[], None] | None = None,
    ) -> tuple[asyncio.Task[None], asyncio.Future[bytes]]:
        """Queue a command for writing.

        Commands are written in the order of submission, each one after the reply to the preceding
        command has been received, or after 2 s without a reply. The method returns a task, which
        completes when the command has been written, and a future of the plaintext of the reply. A
        caller that is cancelled while awaiting one of them must not propagate the cancellation to
        it.
        """
        frame = protocol.encode_command(self.key, command, parameters)
        loop = asyncio.get_running_loop()
        reply: asyncio.Future[bytes] = loop.create_future()
        reply.add_done_callback(_retrieve)
        task = loop.create_task(self._write(command, frame, reply, before_write))
        self._writes.add(task)
        task.add_done_callback(self._writes.discard)
        task.add_done_callback(_retrieve)
        return task, reply

    async def _write(
        self,
        command: protocol.Command,
        frame: bytes,
        reply: asyncio.Future[bytes],
        before_write: Callable[[], None] | None,
    ) -> None:
        await self._command_lock.acquire()
        try:
            if self._lost or self._closed:
                raise ConnectionLostError(_LOST)
            if before_write is not None:
                before_write()
            self._awaited = [entry for entry in self._awaited if not entry[1].done()]
            self._awaited.append((command, reply))
            try:
                await self._client.write_gatt_char(protocol.REQUEST, frame, response=False)
            except BleakBluetoothNotAvailableError:
                raise
            except Exception as error:
                raise ConnectionLostError(
                    f"A command could not be sent to the device. {_CHECK_DEVICE}"
                ) from error
        except BaseException:
            self._awaited = [entry for entry in self._awaited if entry[1] is not reply]
            self._command_lock.release()
            raise
        self._release_on(reply)

    def _release_on(self, reply: asyncio.Future[bytes]) -> None:
        released = False

        def release(*_: object) -> None:
            nonlocal released
            if not released:
                released = True
                timer.cancel()
                self._command_lock.release()

        timer = asyncio.get_running_loop().call_later(_REPLY_SECONDS, release)
        reply.add_done_callback(release)

    async def request(
        self, command: protocol.Command, minimum_length: int, parameters: bytes = b""
    ) -> bytes:
        (reply,) = await self.requests((command, minimum_length, parameters))
        return reply

    async def requests(self, *requests: tuple[protocol.Command, int, bytes]) -> list[bytes]:
        """Write commands in succession and return the plaintexts of their replies.

        Each request consists of a command, the minimum length of its reply and the parameters. The
        commands are queued together, so that no other command is written between them. Commands are
        written in the order of the calls, as described for submit(). A command whose writing has
        not begun when the caller is cancelled is not written.
        """
        caller = cast("asyncio.Task[Any]", asyncio.current_task())
        cancellations = caller.cancelling()
        writing: set[int] = set()

        def begin(index: int) -> None:
            # The write can become due before the caller has processed its cancellation.
            if caller.cancelling() > cancellations:
                raise asyncio.CancelledError
            writing.add(index)

        submitted = [
            self.submit(command, parameters, partial(begin, index))
            for index, (command, _, parameters) in enumerate(requests)
        ]
        try:
            replies = []
            for (_, minimum_length, _), (task, reply) in zip(requests, submitted, strict=True):
                await _outcome(task)
                replies.append(protocol.check_reply(await _outcome(reply), minimum_length))
            return replies
        except asyncio.CancelledError:
            for index, (task, _) in enumerate(submitted):
                if index not in writing:
                    task.cancel()
            raise

    def _fail_awaited(self, error: Exception) -> None:
        for _, reply in self._awaited:
            if not reply.done():
                reply.set_exception(error)

    def _disconnected(self, _client: BleakClient) -> None:
        if self._closed or self._lost:
            return
        self._lost = True
        self._fail_awaited(ConnectionLostError(_LOST))
        self._on_lost(self)

    def _reply(self, _characteristic: BleakGATTCharacteristic, data: bytearray) -> None:
        awaited = [entry for entry in self._awaited if not entry[1].done()]
        if not awaited:
            return
        try:
            plaintext = protocol.decode_reply(self.key, bytes(data))
        except ProtocolError as error:
            # An invalid reply cannot be assigned to a command; therefore every waiting call fails.
            for _, reply in awaited:
                # A separate instance per caller, with the cause of the original exception.
                copy = ProtocolError(str(error))
                copy.__cause__ = error.__cause__
                reply.set_exception(copy)
            return
        for command, reply in awaited:
            if command == plaintext[0]:
                reply.set_result(plaintext)

    def _temperature(self, _characteristic: BleakGATTCharacteristic, data: bytearray) -> None:
        self._on_temperature(bytes(data))

    def _density(self, _characteristic: BleakGATTCharacteristic, data: bytearray) -> None:
        self._on_density(bytes(data))

    def _battery(self, _characteristic: BleakGATTCharacteristic, data: bytearray) -> None:
        if data:
            self.battery = data[0]
            self._on_battery(data[0])
