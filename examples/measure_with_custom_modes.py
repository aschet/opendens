"""Custom measurement modes.

A mode receives all readings of the measurement and returns None to continue, or the result.
"""

from __future__ import annotations

import asyncio
import statistics
from collections.abc import Sequence

import opendensity

# Limits of the custom modes. The values are examples and are not validated.
AVERAGING_TIME = 20.0  # seconds
DRIFT_WINDOW = 30.0  # seconds
MAX_DRIFT = 0.0005  # g/cm^3 per minute


def mean_result(readings: Sequence[opendensity.Reading]) -> opendensity.MeasurementResult:
    """Return the mean of the readings as the result."""
    return opendensity.MeasurementResult(
        density=statistics.fmean(reading.density for reading in readings),
        temperature=statistics.fmean(reading.temperature for reading in readings),
        readings=tuple(readings),
    )


def fixed_time(readings: Sequence[opendensity.Reading]) -> opendensity.MeasurementResult | None:
    """Terminate after a fixed duration; the result is the mean of all readings."""
    if readings[-1].elapsed - readings[0].elapsed < AVERAGING_TIME:
        return None
    return mean_result(readings)


def low_drift(readings: Sequence[opendensity.Reading]) -> opendensity.MeasurementResult | None:
    """Terminate when the density drift is within the limit and return the mean of the window."""
    latest = readings[-1].elapsed
    recent = [reading for reading in readings if latest - reading.elapsed <= DRIFT_WINDOW]
    if len(recent) < 10 or latest - readings[0].elapsed < DRIFT_WINDOW:
        return None
    minutes = [reading.elapsed / 60 for reading in recent]
    densities = [reading.density for reading in recent]
    if abs(statistics.linear_regression(minutes, densities).slope) > MAX_DRIFT:
        return None
    return mean_result(recent)


async def measure_in(
    device: opendensity.Device, name: str, mode: opendensity.MeasurementMode
) -> None:
    """Measure with a mode and print the result and the standard deviation of its readings."""
    try:
        result = await device.measure(mode=mode, max_duration=300)
    except opendensity.MeasurementError as error:
        print(f"{name}: no result; {len(error.readings)} readings are available.")
        return
    densities = [reading.density for reading in result.readings]
    print(
        f"{name}: {result.density:.5f} g/cm^3, standard deviation "
        f"{statistics.stdev(densities):.5f}, {len(densities)} readings"
    )


async def main() -> None:
    """Run the example."""
    async with await opendensity.find() as device:
        await measure_in(device, "Fixed time", fixed_time)
        await measure_in(device, "Low drift", low_drift)


if __name__ == "__main__":
    asyncio.run(main())
