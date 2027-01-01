# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Formation of readings."""

from __future__ import annotations

import math

from opendensity._readings import ReadingFormer


def test_reading_from_the_first_valid_density() -> None:
    former = ReadingFormer()
    former.add_temperature(20.0)
    for density in (math.nan, 0.0, -0.0):
        assert former.add_density(density, 0.0) is None
    reading = former.add_density(1.3, 2.5)
    assert reading is not None
    assert (reading.elapsed, reading.density, reading.temperature) == (2.5, 1.3, 20.0)
    assert reading.time.utcoffset() is not None
    assert former.add_density(math.nan, 3.0) is None


def test_reading_needs_a_temperature() -> None:
    former = ReadingFormer()
    former.add_temperature(math.nan)
    assert former.add_density(1.0, 0.0) is None
    former.add_temperature(0.0)
    reading = former.add_density(1.1, 0.8)
    assert reading is not None
    assert (reading.density, reading.temperature) == (1.1, 0.0)


def test_temperature_of_the_preceding_interval() -> None:
    former = ReadingFormer()
    former.add_temperature(21.0)
    former.add_temperature(math.nan)
    reading = former.add_density(1.0, 0.0)
    assert reading is not None
    assert reading.temperature == 21.0
