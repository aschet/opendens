# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Evaluation of continuous measurements.

Device.measure_continuously() yields the readings of a continuous measurement as an asynchronous
generator. read_result() applies a measurement mode to such a generator, or to a generator that
yields readings derived from it::

    result = await read_result(device.measure_continuously(), PreciseMode())

The function closes the generator passed to it, which stops the measurement.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator

from opendensity._models import MeasurementResult, Reading
from opendensity.exceptions import MeasurementError
from opendensity.modes import MeasurementMode

MAX_DURATION = 300.0


def check_max_duration(max_duration: float | None) -> None:
    """Raise ValueError for an invalid maximum duration."""
    if max_duration is not None and not max_duration > 0:
        raise ValueError("the maximum duration must be greater than 0")


def no_reading_message(max_duration: float) -> str:
    """Return the message for a measurement that formed no reading within the duration."""
    return (
        f"No reading was obtained within {max_duration:g} s. If this is not expected, switch "
        "the device off and on and try again."
    )


async def read_result(
    readings: AsyncGenerator[Reading, None],
    mode: MeasurementMode,
    max_duration: float | None = MAX_DURATION,
) -> MeasurementResult:
    """Apply a measurement mode to readings and return its result.

    Args:
        readings: Readings, such as those of Device.measure_continuously(). The generator is closed
            before the function returns.
        mode: Measurement mode, see opendensity.modes. It is evaluated on every reading.
        max_duration: Maximum duration in seconds, counted from the call, or None for no limit.

    Raises:
        MeasurementError: The mode yielded no result within the maximum duration, or the readings
            ended without a result. The attribute readings holds the received readings and is empty
            if none was received.
        ValueError: The maximum duration is not greater than 0.

    """
    check_max_duration(max_duration)
    history: list[Reading] = []
    limit = asyncio.timeout(max_duration)
    try:
        # The generator is closed after the time limit has ended; an obtained result is therefore
        # not discarded.
        async with contextlib.aclosing(readings), limit:
            async for reading in readings:
                history.append(reading)
                result = mode(history)
                if result is not None:
                    return result
    except TimeoutError as error:
        if max_duration is None or not limit.expired():
            raise
        raise MeasurementError(_given_up(max_duration, history), history) from error
    raise MeasurementError("The measurement ended before it had a result.", history)


def _given_up(max_duration: float, history: list[Reading]) -> str:
    if not history:
        return no_reading_message(max_duration)
    return (
        f"The measurement had no result within {max_duration:g} s. If it waits for stable "
        "readings, check the sample for bubbles, wait until its temperature has settled and try "
        "again."
    )
