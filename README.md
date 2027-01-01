# opendensity

[![CI](https://github.com/aschet/opendensity/actions/workflows/ci.yml/badge.svg)](https://github.com/aschet/opendensity/actions/workflows/ci.yml)
[![Documentation](https://github.com/aschet/opendensity/actions/workflows/docs.yml/badge.svg)](https://aschet.github.io/opendensity/)

opendensity is a Python library and command-line tool that operates the [EasyDens Gen. 2](https://www.anton-paar.com/corp-en/products/details/beer-hydrometer-easydens/) density meter via Bluetooth Low Energy. It measures the density of a liquid and its temperature. The settings of the device can be displayed and changed.

opendensity is not published, endorsed or supported by Anton Paar GmbH. The names Anton Paar and EasyDens belong to their respective owners and are used only to identify the product.

The communication with the device follows the independently written [EasyDens Gen. 2 Bluetooth Protocol Specification, version 1.0.0](https://github.com/aschet/ed-gen2-protocol/blob/v1.0.0/PROTOCOL.md). The measurement modes are defined by opendensity and do not correspond to those of the manufacturer's application, so measurement results can differ.

## Installation

The package requires Python 3.11 or newer and a host with Bluetooth Low Energy. On Linux, BlueZ is required.

```bash
pip install git+https://github.com/aschet/opendensity.git
```

## Usage

```python
import asyncio
import contextlib

import opendensity


async def main():
    async with await opendensity.find() as device:
        fast = await device.measure()
        precise = await device.measure(mode=opendensity.PreciseMode())
        print(fast.density, precise.density, precise.temperature)

        async with contextlib.aclosing(device.measure_continuously()) as readings:
            async for reading in readings:
                print(reading.density, reading.temperature)
                if reading.elapsed > 30:
                    break


asyncio.run(main())
```

The method measure() returns the result of a fast measurement. With the argument mode=opendensity.PreciseMode(), the measurement terminates when the readings are stable. The method measure_continuously() yields every reading when it is received. Leaving the contextlib.aclosing() block stops the measurement.

## Documentation

- [Documentation](https://aschet.github.io/opendensity/) with command line reference, examples and API reference
- [Examples](https://github.com/aschet/opendensity/tree/main/examples)

## Command Line

The program opendensity provides the functions of the library on the command line. It can also be started with python -m opendensity.

| Command | Function |
|---|---|
| scan | Lists the devices in range. |
| measure | Measures density and temperature. |
| settings | Displays the settings and the battery charge. |
| led | Sets the LED brightness. |
| standby | Sets the standby time. |
| adjust | Writes the offset of the zero adjustment. |
| reset | Restores the factory settings. |

### Device Selection

The command scan outputs one line for each device in range, consisting of the serial number and the address of the device. All other commands connect to the first device found. If several devices are in range, the option --serial selects one of them by its serial number. A device that is connected to another application is not found.

```bash
opendensity scan
opendensity measure --serial 12345678
```

### Measurement

Without further options, the command measure performs a fast measurement.

```bash
opendensity measure
opendensity measure --precise
opendensity measure --continuous 60 --output readings.csv
```

| Option | Effect |
|---|---|
| --precise | Terminates the measurement when the readings are stable. |
| --continuous [SECONDS] | Outputs every reading as CSV for the given duration. Without a value, the measurement is ended with Ctrl+C. |
| --output FILE | Writes the CSV data to a file instead of standard output. Requires --continuous. |

## Development

```bash
python3 -m venv .venv  # Windows: python -m venv .venv
source .venv/bin/activate  # Windows (PowerShell): .venv\Scripts\Activate.ps1
pip install -e . --group dev
pre-commit install
pytest
pre-commit run --all-files
pip-audit --skip-editable
```
