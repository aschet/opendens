"""Read the settings of all devices in range."""

from __future__ import annotations

import asyncio

import opendensity


async def main() -> None:
    """Run the example."""
    for device in await opendensity.scan():
        async with device:
            adjustment = await device.adjustment()
            print(f"Device {device.serial}")
            print(f"  LED brightness: {await device.led()}")
            print(f"  Standby time:   {await device.standby()} s")
            print(f"  Offset:         {adjustment.offset:.9g} g/cm^3")


if __name__ == "__main__":
    asyncio.run(main())
