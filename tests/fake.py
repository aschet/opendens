# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Simulated EasyDens as substitute for the Bluetooth connection, and a virtual clock."""

from __future__ import annotations

import asyncio
import gc
import itertools
import selectors
import struct
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from typing import Any, ClassVar, TypeVar

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

SERVICE = "41500000-d278-11eb-b8bc-0242ac130003"
DENSITY = "41500001-d278-11eb-b8bc-0242ac130003"
TEMPERATURE = "41500002-d278-11eb-b8bc-0242ac130003"
REQUEST = "41500003-d278-11eb-b8bc-0242ac130003"
REPLY = "41500004-d278-11eb-b8bc-0242ac130003"
SERIAL_NUMBER = "00002a25-0000-1000-8000-00805f9b34fb"
SOFTWARE_REVISION = "00002a28-0000-1000-8000-00805f9b34fb"
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"

_T = TypeVar("_T")

# Temperature and density of one transmission interval. Bytes are transmitted unchanged.
Sample = tuple[float | bytes | None, float | bytes | None]
Callback = Callable[[Any, bytearray], None]


class _Selector(selectors.DefaultSelector):
    """Advance a virtual clock instead of sleeping."""

    def __init__(self) -> None:
        super().__init__()
        self.elapsed = 0.0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        events = super().select(0)
        if not events:
            if timeout is None:
                raise RuntimeError("the test is deadlocked: nothing is scheduled")
            self.elapsed += max(timeout, 0)
        return events


class VirtualLoop(asyncio.SelectorEventLoop):
    """Event loop with a virtual clock."""

    def __init__(self) -> None:
        """Start the clock at zero."""
        self._virtual = _Selector()
        super().__init__(self._virtual)

    def time(self) -> float:
        return self._virtual.elapsed


def run(coroutine: Coroutine[Any, Any, _T]) -> _T:
    """Run a coroutine on virtual time; errors that asyncio only reports fail the test."""
    reported: list[str] = []
    with asyncio.Runner(loop_factory=VirtualLoop) as runner:
        runner.get_loop().set_exception_handler(
            lambda _, context: reported.append(f"{context['message']}: {context.get('exception')}")
        )
        result = runner.run(coroutine)
        gc.collect()
    assert not reported, reported
    return result


def now() -> float:
    return asyncio.get_running_loop().time()


async def collect(readings: AsyncIterator[_T], received: list[_T]) -> None:
    async for reading in readings:
        received.append(reading)


def constant(temperature: float | None, density: float) -> Iterable[Sample]:
    return itertools.repeat((temperature, density))


@dataclass
class FakeDevice:
    """Simulated EasyDens."""

    serial: str = "12345678"
    address: str = "AA:BB:CC:DD:EE:FF"
    firmware: str = "002.001.000"
    battery: int = 93
    led: int = 50
    standby: int = 300
    offset: float = 0.0
    gain: float = 1.0
    samples: Callable[[], Iterable[Sample]] = lambda: constant(23.7, 1.0416)
    first_delay: float = 1.0
    interval: float = 0.8
    reply_delay: float = 0.05
    start_data: int = 1
    statuses: dict[int, int] = field(default_factory=dict)
    plaintexts: dict[int, bytes] = field(default_factory=dict)
    frames: dict[int, bytes] = field(default_factory=dict)
    muted: set[int] = field(default_factory=set)
    failures: set[str] = field(default_factory=set)
    errors: dict[str, BaseException] = field(default_factory=dict)
    commands: list[tuple[float, bytes]] = field(default_factory=list)
    events: list[tuple[float, str]] = field(default_factory=list)
    connected: bool = False
    disconnect_delay: float = 0.0
    _callbacks: dict[str, Callback] = field(default_factory=dict)
    _lost: Callable[[Any], None] | None = None
    _emitter: asyncio.Task[None] | None = None
    _stopped_at: float = -1000.0

    @property
    def codes(self) -> list[int]:
        return [plaintext[0] for _, plaintext in self.commands]

    @property
    def key(self) -> bytes:
        return self.serial.encode() * 4

    def encrypt(self, plaintext: bytes) -> bytes:
        padder = padding.PKCS7(128).padder()
        data = padder.update(plaintext) + padder.finalize()
        encryptor = Cipher(algorithms.AES(self.key), modes.CBC(bytes(16))).encryptor()
        return encryptor.update(data) + encryptor.finalize()

    def decrypt(self, ciphertext: bytes) -> bytes:
        decryptor = Cipher(algorithms.AES(self.key), modes.CBC(bytes(16))).decryptor()
        data = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(data) + unpadder.finalize()

    def frame(self, plaintext: bytes) -> bytes:
        payload = self.encrypt(plaintext)
        return bytes([0x80, len(payload)]) + payload

    def notify(self, characteristic: str, value: bytes) -> None:
        callback = self._callbacks.get(characteristic)
        if self.connected and callback is not None:
            callback(None, bytearray(value))

    def reply(self, plaintext: bytes) -> None:
        self.notify(REPLY, self.frame(plaintext))

    def drop(self) -> None:
        """Disconnect from the side of the device."""
        lost, self._lost = self._lost, None
        self._release()
        if lost is not None:
            lost(None)

    def _release(self) -> None:
        self.connected = False
        self._callbacks.clear()
        self._stop_emitting()

    def _stop_emitting(self) -> None:
        if self._emitter is not None:
            self._emitter.cancel()
            self._emitter = None

    async def _emit(self) -> None:
        await asyncio.sleep(self.first_delay)
        for temperature, density in self.samples():
            for characteristic, value in ((TEMPERATURE, temperature), (DENSITY, density)):
                if isinstance(value, bytes):
                    self.notify(characteristic, value)
                elif value is not None:
                    self.notify(characteristic, self.encrypt(struct.pack("<f", value)))
            await asyncio.sleep(self.interval)

    def receive(self, plaintext: bytes) -> None:
        self.commands.append((now(), plaintext))
        code = plaintext[0]
        data = b""
        if code == 0x01:
            started = self.start_data if now() - self._stopped_at >= 0.2 else 0
            data = bytes([started])
            if started and not self.statuses.get(code):
                self._stop_emitting()
                self._emitter = asyncio.get_running_loop().create_task(self._emit())
        elif code == 0x02:
            self._stopped_at = now()
            self._stop_emitting()
        elif code == 0x05:
            self.led = plaintext[1]
        elif code == 0x09:
            self.standby = int.from_bytes(plaintext[1:3], "little")
        elif code == 0x08:
            self.offset, self.gain = struct.unpack("<ff", plaintext[1:9])
        elif code == 0x0A:
            self.offset, self.gain = 0.0, 1.0
        elif code == 0x0F:
            data = bytes([self.led])
        elif code == 0x10:
            data = struct.pack("<H", self.standby)
        elif code == 0x11:
            data = struct.pack("<ff", self.offset, self.gain)
        if code in self.muted:
            return
        reply = self.plaintexts.get(code, bytes([code, self.statuses.get(code, 0)]) + data)
        frame = self.frames.get(code, self.frame(reply))
        asyncio.get_running_loop().call_later(self.reply_delay, self.notify, REPLY, frame)

    # Interface of bleak

    def client(self, _target: object, disconnected_callback: Callable[[Any], None]) -> FakeClient:
        return FakeClient(self, disconnected_callback)

    @property
    def ble_device(self) -> BLEDevice:
        return BLEDevice(self.address, self.serial, None)

    def advertisement(
        self, local_name: str | None = None, services: Iterable[str] = (SERVICE,)
    ) -> AdvertisementData:
        return AdvertisementData(local_name, {}, {}, list(services), None, -60, ())


class FakeClient:
    """Substitute for BleakClient."""

    def __init__(self, device: FakeDevice, lost: Callable[[Any], None]) -> None:
        """Connect the client with the simulated device."""
        self._device = device
        self._lost_callback = lost

    def _record(self, event: str) -> None:
        self._device.events.append((now(), event))
        if event in self._device.errors:
            raise self._device.errors[event]
        if event in self._device.failures:
            raise BleakError(f"{event} failed")

    async def connect(self) -> None:
        self._record("connect")
        self._device.connected = True
        self._device._lost = self._lost_callback

    async def disconnect(self) -> None:
        if not self._device.connected:
            return
        self._record("disconnect")
        await asyncio.sleep(self._device.disconnect_delay)
        self._device._release()

    async def read_gatt_char(self, characteristic: str) -> bytearray:
        name = {SERIAL_NUMBER: "serial", SOFTWARE_REVISION: "firmware", BATTERY: "battery"}[
            characteristic
        ]
        self._record(name)
        values = {
            "serial": self._device.serial.encode(),
            "firmware": self._device.firmware.encode(),
            "battery": bytes([self._device.battery]),
        }
        return bytearray(values[name])

    async def start_notify(self, characteristic: str, callback: Callback) -> None:
        self._record(f"notify {characteristic[7]}")
        self._device._callbacks[characteristic] = callback

    async def write_gatt_char(self, characteristic: str, data: bytes, response: bool) -> None:
        assert characteristic == REQUEST
        assert response is False
        self._record("write")
        if not self._device.connected:
            raise BleakError("not connected")
        assert data[0] == 0x80
        assert data[1] == len(data) - 2
        self._device.receive(self._device.decrypt(data[2:]))


class FakeScanner:
    """Substitute for BleakScanner that reports the advertisements of the given devices."""

    found: ClassVar[list[tuple[BLEDevice, AdvertisementData]]] = []
    error: ClassVar[BaseException | None] = None

    @classmethod
    async def discover(
        cls, timeout: float, return_adv: bool
    ) -> dict[str, tuple[BLEDevice, AdvertisementData]]:
        if cls.error is not None:
            raise cls.error
        await asyncio.sleep(timeout)
        return {device.address: (device, advertisement) for device, advertisement in cls.found}

    @classmethod
    async def find_device_by_filter(
        cls, matches: Callable[[BLEDevice, AdvertisementData], bool], timeout: float
    ) -> BLEDevice | None:
        if cls.error is not None:
            raise cls.error
        for device, advertisement in cls.found:
            if matches(device, advertisement):
                return device
        await asyncio.sleep(timeout)
        return None


class FakeAdapter:
    """Substitute for BleakAdapter."""

    connected: ClassVar[list[BLEDevice]] = []
    error: ClassVar[BaseException | None] = None

    @classmethod
    async def get(cls) -> FakeAdapter:
        if cls.error is not None:
            raise cls.error
        return cls()

    async def get_connected_devices(self, service_uuids: list[str]) -> list[BLEDevice]:
        assert service_uuids == [SERVICE]
        return list(self.connected)
