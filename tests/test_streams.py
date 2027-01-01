# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Custom measurement modes and read_result()."""

from __future__ import annotations

import asyncio
import itertools
import math
from collections.abc import AsyncGenerator, Sequence
from datetime import UTC, datetime

import pytest

import opendensity
from fake import FakeDevice, run

START, STOP = 0x01, 0x02


class Source:
    """Readings with the given densities, one per second."""

    def __init__(self, *densities: float, temperature: float = 20.0) -> None:
        """Create the generator."""
        self.closed = False
        self.stream = self._readings(densities, temperature)

    async def _readings(
        self, densities: Sequence[float], temperature: float
    ) -> AsyncGenerator[opendensity.Reading, None]:
        try:
            for second, density in enumerate(densities):
                if second:
                    await asyncio.sleep(1)
                yield opendensity.Reading(datetime.now(UTC), float(second), density, temperature)
        finally:
            self.closed = True


def two(readings: Sequence[opendensity.Reading]) -> opendensity.MeasurementResult | None:
    return opendensity.MeasurementResult.from_latest(readings) if len(readings) == 2 else None


def never(_readings: Sequence[opendensity.Reading]) -> None:
    return None


def test_read_result_returns_the_reading_that_gives_the_result() -> None:
    source = Source(1.0, 2.0, 3.0)
    assert run(opendensity.read_result(source.stream, two)).density == 2.0
    assert source.closed


@pytest.mark.parametrize(
    ("max_duration", "message"), [(1.5, "no result within 1.5 s"), (None, "ended")]
)
def test_read_result_without_result(max_duration: float | None, message: str) -> None:
    source = Source(1.0, 2.0, 3.0)
    with pytest.raises(opendensity.MeasurementError, match=message) as raised:
        run(opendensity.read_result(source.stream, never, max_duration))
    assert source.closed
    assert [reading.density for reading in raised.value.readings][:2] == [1.0, 2.0]


@pytest.mark.parametrize("max_duration", [0.0, -1.0, math.nan])
def test_invalid_duration(max_duration: float) -> None:
    with pytest.raises(ValueError, match="duration"):
        run(opendensity.read_result(Source().stream, never, max_duration))


def test_read_result_stops_the_measurement_of_a_device(easydens: FakeDevice) -> None:
    easydens.samples = lambda: ((20.0, float(number)) for number in itertools.count(1))

    async def scenario() -> float:
        async with await opendensity.find() as device:
            result = await opendensity.read_result(device.measure_continuously(), two)
            # The measurement is stopped when the result is obtained.
            await device.led()
            assert easydens.codes == [START, STOP, 0x0F]
            return result.density

    assert run(scenario()) == 2.0


def test_custom_mode_of_measure(easydens: FakeDevice) -> None:
    async def scenario() -> float:
        async with await opendensity.find() as device:
            return (await device.measure(mode=two)).readings[-1].elapsed

    assert run(scenario()) > 0
    assert easydens.codes == [START, STOP]


def test_error_of_a_custom_mode_stops_the_measurement(easydens: FakeDevice) -> None:
    def failing(_readings: Sequence[opendensity.Reading]) -> None:
        raise KeyError("custom")

    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.measure(mode=failing)

    with pytest.raises(KeyError):
        run(scenario())
    assert easydens.codes == [START, STOP]


def test_result_is_kept_if_closing_outlasts_the_limit() -> None:
    async def slow_to_close() -> AsyncGenerator[opendensity.Reading, None]:
        try:
            for density in (1.0, 2.0):
                yield opendensity.Reading(datetime.now(UTC), 0.0, density, 20.0)
        finally:
            await asyncio.sleep(10)

    assert run(opendensity.read_result(slow_to_close(), two, 1.0)).density == 2.0


def test_timeout_of_the_mode_is_passed_on() -> None:
    def failing(_readings: Sequence[opendensity.Reading]) -> None:
        raise TimeoutError("from the mode")

    with pytest.raises(TimeoutError, match="from the mode"):
        run(opendensity.read_result(Source(1.0).stream, failing))
