# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Fixtures that replace the Bluetooth adapter."""

from __future__ import annotations

import pytest

import opendensity._discovery
import opendensity._session
from fake import FakeAdapter, FakeDevice, FakeScanner


@pytest.fixture(autouse=True)
def easydens(monkeypatch: pytest.MonkeyPatch) -> FakeDevice:
    """Replace the Bluetooth connection with an advertising simulated device."""
    device = FakeDevice()
    monkeypatch.setattr(opendensity._session, "BleakClient", device.client)
    monkeypatch.setattr(opendensity._discovery, "BleakScanner", FakeScanner)
    monkeypatch.setattr(opendensity._discovery, "BleakAdapter", FakeAdapter)
    monkeypatch.setattr(
        FakeScanner, "found", [(device.ble_device, device.advertisement(device.serial))]
    )
    monkeypatch.setattr(FakeScanner, "error", None)
    monkeypatch.setattr(FakeAdapter, "connected", [])
    monkeypatch.setattr(FakeAdapter, "error", None)
    return device
