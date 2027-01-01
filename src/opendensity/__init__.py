# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Library for the EasyDens Gen. 2 density meter.

The package is not published, endorsed or supported by Anton Paar GmbH. The names Anton Paar and
EasyDens belong to their respective owners and are used only to identify the product.

A device is obtained with find() or scan(), see Device:

    async with await opendensity.find() as device:
        result = await device.measure()
        print(result.density, result.temperature)

All exceptions of the package are derived from OpenDensityError. If Bluetooth is unavailable, the
exception of the Bluetooth library bleak is raised.
"""

from __future__ import annotations

from opendensity._device import Device
from opendensity._discovery import find, scan
from opendensity._models import Adjustment, LedBrightness, MeasurementResult, Reading
from opendensity.exceptions import (
    AdjustmentMismatchError,
    CommandError,
    ConnectionFailedError,
    ConnectionLostError,
    DeviceBusyError,
    DeviceNotFoundError,
    MeasurementError,
    OpenDensityError,
    ProtocolError,
)
from opendensity.modes import FastMode, MeasurementMode, PreciseMode
from opendensity.streams import read_result

__version__ = "1.0.0"

__all__ = [
    "Adjustment",
    "AdjustmentMismatchError",
    "CommandError",
    "ConnectionFailedError",
    "ConnectionLostError",
    "Device",
    "DeviceBusyError",
    "DeviceNotFoundError",
    "FastMode",
    "LedBrightness",
    "MeasurementError",
    "MeasurementMode",
    "MeasurementResult",
    "OpenDensityError",
    "PreciseMode",
    "ProtocolError",
    "Reading",
    "__version__",
    "find",
    "read_result",
    "scan",
]
