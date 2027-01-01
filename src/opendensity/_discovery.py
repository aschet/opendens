# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Discovery of devices.

A device advertises its serial number as local name, together with the UUID of its measuring
service. The service UUID identifies the device type. The scan is not filtered by this UUID, because
bluetoothd of BlueZ 5.87 crashes on a match during a filtered scan.
"""

from __future__ import annotations

import math
import sys

from bleak import BleakAdapter, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from opendensity import _protocol as protocol
from opendensity._device import Device
from opendensity.exceptions import DeviceNotFoundError


def check_timeout(timeout: float) -> None:
    if not (math.isfinite(timeout) and timeout > 0):
        raise ValueError("the timeout must be a finite number greater than 0")


def _is_device(advertisement: AdvertisementData) -> bool:
    return protocol.MEASURING_SERVICE in (uuid.lower() for uuid in advertisement.service_uuids)


def _keeps_connections() -> bool:
    # On Linux, a connection can persist after the program that opened it has ended. The device then
    # does not advertise.
    return sys.platform == "linux"


async def _connected_devices() -> list[BLEDevice]:
    if not _keeps_connections():
        return []
    try:
        adapter = await BleakAdapter.get()
        return await adapter.get_connected_devices([protocol.MEASURING_SERVICE])
    except Exception:
        return []


async def scan(timeout: float = 10) -> list[Device]:
    """Return all devices that are advertising or, on Linux, still connected.

    A device connected to another host or application does not advertise and is not found. On Linux,
    a connection can persist after the program that opened it has ended; such devices are included.

    Args:
        timeout: Duration of the scan in seconds.

    Returns:
        The devices, not yet connected; an empty list if none was found.

    Raises:
        ValueError: The timeout is not a finite number greater than 0.
        bleak.exc.BleakError: Bluetooth is not available.

    """
    check_timeout(timeout)
    found = await BleakScanner.discover(timeout, return_adv=True)
    devices = {
        device.address: Device(device, advertisement.local_name)
        for device, advertisement in found.values()
        if _is_device(advertisement)
    }
    for device in await _connected_devices():
        devices.setdefault(device.address, Device(device, device.name))
    return list(devices.values())


async def find(serial: str | None = None, timeout: float = 20) -> Device:
    """Return the first device found, or the device with the given serial number.

    The search terminates when a matching device is found. A device connected to another host or
    application does not advertise and is not found. On Linux, a connection can persist after the
    program that opened it has ended; such a device is found as well.

    Args:
        serial: Serial number of the required device, 8 characters.
        timeout: Maximum search time in seconds.

    Returns:
        The device, not yet connected. The connection is established by an async with block.

    Raises:
        DeviceNotFoundError: No matching device was found within the timeout.
        ValueError: The timeout is not a finite number greater than 0.
        bleak.exc.BleakError: Bluetooth is not available.

    """
    check_timeout(timeout)
    for device in await _connected_devices():
        if serial is None or device.name == serial:
            return Device(device, device.name)

    local_name: str | None = None

    def matches(device: BLEDevice, advertisement: AdvertisementData) -> bool:
        nonlocal local_name
        if not _is_device(advertisement):
            return False
        if serial is not None and serial not in (advertisement.local_name, device.name):
            return False
        local_name = advertisement.local_name
        return True

    found = await BleakScanner.find_device_by_filter(matches, timeout)
    if found is None:
        wanted = "No EasyDens" if serial is None else f"No EasyDens with serial number {serial}"
        raise DeviceNotFoundError(
            f"{wanted} was found within {timeout:g} s. Check that it is switched on, in range "
            "and not connected to another app or computer."
        )
    return Device(found, local_name)
