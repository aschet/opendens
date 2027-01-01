# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Measurement modes.

A measurement mode defines the termination criterion of a measurement and the computation of its
result. It is a callable that receives all readings of the measurement, the latest one last, and
returns None to continue the measurement or a MeasurementResult to terminate it::

    mode(readings) -> MeasurementResult | None

FastMode terminates the measurement when the required number of readings has been formed, by default
one. PreciseMode terminates it when the readings are stable. A custom callable can be used as a
mode; its result is the latest reading or a value calculated from the readings, such as their mean.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from opendensity._models import MeasurementResult, Reading

MeasurementMode = Callable[[Sequence[Reading]], MeasurementResult | None]


def _spread(values: Sequence[float]) -> float:
    return max(values) - min(values)


def _check_min_readings(min_readings: int) -> None:
    if min_readings < 1:
        raise ValueError("the minimum number of readings must be 1 or greater")


@dataclass(frozen=True)
class FastMode:
    """Mode without a stability criterion.

    The result has the density and temperature of the latest reading.

    Attributes:
        min_readings: Number of readings required for the result.

    Raises:
        ValueError: The number is less than 1.

    """

    min_readings: int = 1

    def __post_init__(self) -> None:
        """Validate the limit."""
        _check_min_readings(self.min_readings)

    def __call__(self, readings: Sequence[Reading]) -> MeasurementResult | None:
        """Return the result if the required number of readings is reached, otherwise None."""
        if len(readings) < self.min_readings:
            return None
        return MeasurementResult.from_latest(readings)


@dataclass(frozen=True)
class PreciseMode:
    """Mode with a stability criterion.

    The readings are stable if the densities and the temperatures of the readings in a time window
    differ by no more than the respective tolerance.

    The result has the density and temperature of the latest reading; its readings are those of the
    window. The window ends with the latest reading, extends back to the latest reading that is at
    least the window length older and contains at least the minimum number of readings.

    Attributes:
        window: Length of the time window in seconds.
        min_readings: Minimum number of readings in the window.
        density_tolerance: Maximum permitted difference between the densities in g/cm³.
        temperature_tolerance: Maximum permitted difference between the temperatures in °C.

    Raises:
        ValueError: A limit is outside its range.

    """

    # The window and the temperature tolerance are those of the Precise mode of the DMA 35
    # portable density meter: Anton Paar GmbH. (2021, February 15). DMA 35: Instruction manual
    # and safety information (Document No. E28IB002EN-N), section 7.1.
    # https://www.anton-paar.com/?eID=documentsDownload&document=60251&L=0
    window: float = 10.0
    min_readings: int = 5
    density_tolerance: float = 0.001
    temperature_tolerance: float = 0.2

    def __post_init__(self) -> None:
        """Validate the limits."""
        if not (math.isfinite(self.window) and self.window >= 0):
            raise ValueError("the window must be a finite number of 0 or greater")
        _check_min_readings(self.min_readings)
        if not (self.density_tolerance >= 0 and self.temperature_tolerance >= 0):
            raise ValueError("a tolerance must be 0 or greater")

    def __call__(self, readings: Sequence[Reading]) -> MeasurementResult | None:
        """Return the result if the readings are stable, otherwise None."""
        count = len(readings)
        if count < self.min_readings:
            return None
        latest = readings[-1].elapsed
        start = 0
        for index in range(count - 1, -1, -1):
            if latest - readings[index].elapsed >= self.window:
                start = index
                break
        start = min(start, count - self.min_readings)
        if latest - readings[start].elapsed < self.window:
            return None
        window = readings[start:]
        densities = [reading.density for reading in window]
        temperatures = [reading.temperature for reading in window]
        if any(map(math.isnan, temperatures)):
            return None
        if any(map(math.isinf, densities)):
            return None
        # The condition is stated positively: the spread of infinite values is NaN, for which every
        # comparison is false.
        stable = (
            _spread(densities) <= self.density_tolerance
            and _spread(temperatures) <= self.temperature_tolerance
        )
        return MeasurementResult.from_latest(window) if stable else None
