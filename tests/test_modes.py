# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Measurement modes."""

from __future__ import annotations

import math
import struct
from datetime import UTC, datetime

import pytest

from opendensity import FastMode, PreciseMode, Reading


def series(
    times: list[float],
    densities: list[float] | None = None,
    temperatures: list[float] | None = None,
) -> list[Reading]:
    densities = densities or [1.0] * len(times)
    temperatures = temperatures or [20.0] * len(times)
    return [
        Reading(datetime.now(UTC), time, density, temperature)
        for time, density, temperature in zip(times, densities, temperatures, strict=True)
    ]


def test_fast_mode_returns_the_latest_reading() -> None:
    readings = series([0.0], densities=[1.5], temperatures=[21.0])
    result = FastMode()(readings)
    assert result is not None
    assert (result.density, result.temperature, result.readings) == (1.5, 21.0, tuple(readings))


def test_fast_mode_with_a_number_of_readings() -> None:
    readings = series([0, 1, 2], densities=[1.0, 2.0, 3.0])
    assert FastMode(3)(readings[:2]) is None
    result = FastMode(3)(readings)
    assert result is not None
    assert result.density == 3.0


def test_fast_mode_needs_at_least_one_reading() -> None:
    with pytest.raises(ValueError, match="must be"):
        FastMode(0)


def test_stable() -> None:
    assert PreciseMode()(series([0, 2.5, 5, 7.5, 10]))


def test_result_holds_the_window() -> None:
    readings = series([float(t) for t in range(21)], densities=[2.0] * 10 + [1.0] * 11)
    result = PreciseMode()(readings)
    assert result is not None
    assert (result.density, result.temperature) == (1.0, 20.0)
    assert result.readings == tuple(readings[10:])


def test_at_least_five_readings() -> None:
    assert not PreciseMode()(series([0, 5, 10, 15]))


def test_window_of_at_least_ten_seconds() -> None:
    assert not PreciseMode()(series([0, 2, 4, 6, 9.9]))


def test_window_starts_at_the_latest_reading_ten_seconds_old() -> None:
    times = [float(t) for t in range(21)]
    assert PreciseMode()(series(times, densities=[2.0] * 10 + [1.0] * 11))
    assert not PreciseMode()(series(times, densities=[2.0] * 11 + [1.0] * 10))


def test_window_holds_at_least_five_readings() -> None:
    times = [0.0, 1.0, 2.0, 3.0, 40.0, 60.0]
    assert not PreciseMode()(series(times, densities=[1.0, 2.0, 1.0, 1.0, 1.0, 1.0]))
    assert PreciseMode()(series(times, densities=[2.0, 1.0, 1.0, 1.0, 1.0, 1.0]))


TIMES = [0.0, 3.0, 6.0, 9.0, 12.0]


def single(value: float) -> float:
    """Round to single precision, as transmitted by the device."""
    result: float = struct.unpack("<f", struct.pack("<f", value))[0]
    return result


@pytest.mark.parametrize(
    ("densities", "expected"),
    [
        # In single precision, 1.001 - 1.0 exceeds 0.001.
        ([1.0, 1.0, single(1.001), 1.0, 1.0], False),
        ([1.0, 1.0, 1.0009, 1.0, 1.0], True),
        ([1.0, 1.0, 1.0011, 1.0, 1.0], False),
        ([math.inf] * 5, False),
    ],
)
def test_density_condition(densities: list[float], expected: bool) -> None:
    assert (PreciseMode()(series(TIMES, densities=densities)) is not None) is expected


@pytest.mark.parametrize(
    ("temperatures", "expected"),
    [
        ([20.0, 20.1, 20.0, 20.0, 20.0], True),
        ([20.0, 20.3, 20.0, 20.0, 20.0], False),
        ([20.0, math.nan, 20.0, 20.0, 20.0], False),
        ([math.inf] * 5, False),
    ],
)
def test_temperature_condition(temperatures: list[float], expected: bool) -> None:
    assert (PreciseMode()(series(TIMES, temperatures=temperatures)) is not None) is expected


def test_changed_limits() -> None:
    readings = series([0, 1, 2], densities=[1.0, 1.004, 1.0])
    assert PreciseMode(window=2, min_readings=3, density_tolerance=0.005)(readings)
    assert not PreciseMode(window=2, min_readings=3)(readings)


@pytest.mark.parametrize(
    "limits",
    [
        {"window": -1.0},
        {"window": math.inf},
        {"min_readings": 0},
        {"density_tolerance": -1.0},
        {"temperature_tolerance": math.nan},
    ],
)
def test_invalid_limits(limits: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must be"):
        PreciseMode(**limits)  # type: ignore[arg-type]
