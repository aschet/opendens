# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Data classes returned by the library."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum


class LedBrightness(IntEnum):
    """Brightness levels of the LED."""

    LOW = 10
    MEDIUM = 50
    HIGH = 99


@dataclass(frozen=True)
class Reading:
    """Density and temperature as measured by the device.

    The device transmits density and temperature alternately without assigning them to each other. A
    density can therefore be combined with the temperature of the preceding interval.

    Attributes:
        time: System time with time zone at which the reading was formed.
        elapsed: Time in seconds from the start of the measurement to the reading, taken from a
            monotonic clock.
        density: Density of the sample at the measuring temperature in g/cm³.
        temperature: Temperature of the sample in °C.

    """

    time: datetime
    elapsed: float
    density: float
    temperature: float


@dataclass(frozen=True)
class MeasurementResult:
    """Result of a measurement and the readings on which it is based.

    Attributes:
        density: Density of the result in g/cm³. Depending on the measurement mode, it is the
            density of one reading or a value calculated from several readings.
        temperature: Temperature of the result in °C.
        readings: Readings on which the result is based, the latest one last.

    """

    density: float
    temperature: float
    readings: tuple[Reading, ...]

    @classmethod
    def from_latest(cls, readings: Sequence[Reading]) -> MeasurementResult:
        """Return the result with the density and temperature of the latest reading.

        Args:
            readings: Readings on which the result is based; at least one, the latest one last.

        """
        return cls(readings[-1].density, readings[-1].temperature, tuple(readings))


@dataclass(frozen=True)
class Adjustment:
    """Zero adjustment stored in the device.

    Attributes:
        offset: Offset in g/cm³ that the device adds to every measured density.
        gain: Gain; the factory value is 1.0.

    """

    offset: float
    gain: float
