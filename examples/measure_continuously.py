"""Continuous measurement."""

from __future__ import annotations

import asyncio
from contextlib import aclosing

import opendensity

DURATION = 30.0  # seconds


async def print_readings(device: opendensity.Device) -> None:
    """Print every reading of a continuous measurement."""
    # aclosing() stops the measurement when the loop is left.
    async with aclosing(device.measure_continuously()) as readings:
        async for reading in readings:
            time = reading.time.isoformat(timespec="seconds")
            print(f"{time}  {reading.density:.4f} g/cm^3  {reading.temperature:.1f} °C")
            if reading.elapsed >= DURATION:
                break


async def main() -> None:
    """Run the example."""
    async with await opendensity.find() as device:
        await print_readings(device)


if __name__ == "__main__":
    asyncio.run(main())
