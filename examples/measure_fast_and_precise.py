"""Fast and precise measurement with progress output."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import opendensity


def show_progress(mode: opendensity.MeasurementMode) -> opendensity.MeasurementMode:
    """Return a mode that prints every reading and delegates to the given mode."""

    def mode_with_progress(
        readings: Sequence[opendensity.Reading],
    ) -> opendensity.MeasurementResult | None:
        latest = readings[-1]
        print(f"  {latest.elapsed:5.1f} s  {latest.density:.4f} g/cm^3")
        return mode(readings)

    return mode_with_progress


async def main() -> None:
    """Run the example."""
    async with await opendensity.find() as device:
        print(f"Device {device.serial}, firmware {device.firmware}, battery {device.battery} %")

        fast = await device.measure()
        print(f"Fast:    {fast.density:.4f} g/cm^3 at {fast.temperature:.1f} °C")

        # The limits of the precise mode are adjustable, for example PreciseMode(window=20).
        mode = show_progress(opendensity.PreciseMode())
        try:
            precise = await device.measure(mode=mode, max_duration=120)
        except opendensity.MeasurementError as error:
            print(f"Not stable; {len(error.readings)} readings are available.")
            return
        densities = [reading.density for reading in precise.readings]
        print(f"Precise: {precise.density:.4f} g/cm^3 at {precise.temperature:.1f} °C")
        print(
            f"The {len(densities)} readings of the last window differ by "
            f"{max(densities) - min(densities):.4f} g/cm^3."
        )


if __name__ == "__main__":
    asyncio.run(main())
