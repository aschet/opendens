# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Formation of readings from the measured values.

The device transmits densities and temperatures alternately. A reading is formed on every valid
density after a temperature has been received. NaN does not represent a measured value. A density of
0 is discarded as well.
"""

from __future__ import annotations

import math
from datetime import datetime

from opendensity._models import Reading


class ReadingFormer:
    """Combine the measured values of one measurement into readings."""

    def __init__(self) -> None:
        self._temperature: float | None = None

    def add_temperature(self, temperature: float) -> None:
        if not math.isnan(temperature):
            self._temperature = temperature

    def add_density(self, density: float, elapsed: float) -> Reading | None:
        """Return the reading formed with a density, or None.

        The argument elapsed is the time in seconds since the start of the measurement.
        """
        if math.isnan(density) or density == 0 or self._temperature is None:
            return None
        return Reading(
            time=datetime.now().astimezone(),
            elapsed=elapsed,
            density=density,
            temperature=self._temperature,
        )
