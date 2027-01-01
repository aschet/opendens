# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Discovery of devices."""

from __future__ import annotations

import math

import pytest
from bleak.backends.device import BLEDevice
from bleak.exc import BleakBluetoothNotAvailableError, BleakBluetoothNotAvailableReason

import opendensity
import opendensity._discovery
from fake import FakeAdapter, FakeDevice, FakeScanner, now, run


def test_find_first_device(easydens: FakeDevice) -> None:
    device = run(opendensity.find())
    assert (device.address, device.serial) == (easydens.address, easydens.serial)
    assert (device.firmware, device.battery) == (None, None)
    assert easydens.events == []


@pytest.mark.parametrize("local_name", ["12345678", None])
def test_find_by_local_name_or_device_name(easydens: FakeDevice, local_name: str | None) -> None:
    FakeScanner.found = [(easydens.ble_device, easydens.advertisement(local_name))]
    device = run(opendensity.find("12345678"))
    assert device.serial == local_name


def test_other_devices_are_ignored(easydens: FakeDevice) -> None:
    other = BLEDevice("11:22:33:44:55:66", "12345678", None)
    FakeScanner.found = [
        (other, easydens.advertisement("12345678", services=["180a"])),
        (easydens.ble_device, easydens.advertisement("12345678")),
    ]
    assert run(opendensity.find("12345678")).address == easydens.address


def test_not_found_after_the_timeout() -> None:
    async def scenario() -> float:
        with pytest.raises(opendensity.DeviceNotFoundError, match="87654321"):
            await opendensity.find("87654321", timeout=7)
        return now()

    assert run(scenario()) == pytest.approx(7)


def test_nothing_found(easydens: FakeDevice) -> None:
    FakeScanner.found = []
    with pytest.raises(opendensity.DeviceNotFoundError, match="No EasyDens was found within 20 s"):
        run(opendensity.find())
    assert run(opendensity.scan()) == []


def test_scan_lasts_the_timeout(easydens: FakeDevice) -> None:
    other = BLEDevice("11:22:33:44:55:66", "other", None)
    FakeScanner.found.append((other, easydens.advertisement("other", services=[])))

    async def scenario() -> tuple[list[opendensity.Device], float]:
        return await opendensity.scan(4), now()

    devices, duration = run(scenario())
    assert [device.address for device in devices] == [easydens.address]
    assert duration == pytest.approx(4)
    assert repr(devices[0]) == "Device(address='AA:BB:CC:DD:EE:FF', serial='12345678')"


@pytest.mark.parametrize("timeout", [0, -1, math.nan, math.inf])
def test_invalid_timeout(timeout: float) -> None:
    for coroutine in (opendensity.find(timeout=timeout), opendensity.scan(timeout)):
        with pytest.raises(ValueError, match="timeout"):
            run(coroutine)


def test_unavailable_bluetooth_is_passed_through() -> None:
    error = BleakBluetoothNotAvailableError("off", BleakBluetoothNotAvailableReason.POWERED_OFF)
    FakeScanner.error = error
    for coroutine in (opendensity.find(), opendensity.scan()):
        with pytest.raises(BleakBluetoothNotAvailableError):
            run(coroutine)


class TestConnectedDevices:
    """Devices that remain connected and therefore do not advertise."""

    @pytest.fixture(autouse=True)
    def _still_connected(self, monkeypatch: pytest.MonkeyPatch, easydens: FakeDevice) -> None:
        monkeypatch.setattr(opendensity._discovery, "_keeps_connections", lambda: True)
        FakeScanner.found = []
        FakeAdapter.connected = [easydens.ble_device]

    def test_found_and_scanned(self, easydens: FakeDevice) -> None:
        assert run(opendensity.find()).serial == easydens.serial
        assert run(opendensity.find(easydens.serial)).serial == easydens.serial
        assert [device.serial for device in run(opendensity.scan())] == [easydens.serial]

    def test_other_serial_number(self) -> None:
        with pytest.raises(opendensity.DeviceNotFoundError):
            run(opendensity.find("87654321"))

    def test_failures_are_ignored(self) -> None:
        FakeAdapter.error = OSError("no adapter")
        assert run(opendensity.scan()) == []

    def test_listed_once_if_advertising_too(self, easydens: FakeDevice) -> None:
        FakeScanner.found = [(easydens.ble_device, easydens.advertisement(easydens.serial))]
        assert len(run(opendensity.scan())) == 1


@pytest.mark.parametrize(("platform", "expected"), [("linux", True), ("win32", False)])
def test_connected_devices_on_linux_only(
    monkeypatch: pytest.MonkeyPatch, platform: str, expected: bool
) -> None:
    monkeypatch.setattr("sys.platform", platform)
    assert opendensity._discovery._keeps_connections() is expected


def test_no_connected_devices_elsewhere(
    monkeypatch: pytest.MonkeyPatch, easydens: FakeDevice
) -> None:
    monkeypatch.setattr(opendensity._discovery, "_keeps_connections", lambda: False)
    FakeScanner.found = []
    FakeAdapter.connected = [easydens.ble_device]
    assert run(opendensity.scan()) == []
