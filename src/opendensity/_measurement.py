# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""State of a measurement."""

from __future__ import annotations

import asyncio
from collections import deque

from opendensity import _protocol as protocol
from opendensity._models import Reading
from opendensity._readings import ReadingFormer
from opendensity._session import Session
from opendensity.exceptions import MeasurementError, OpenDensityError

_NOT_STARTED = 0x00


class Measurement:
    """Readings and failure of one measurement, from its start command to its stop command."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.stop_required = False
        self._receiving = False
        self._started = 0.0
        self._former = ReadingFormer()
        self._queue: deque[Reading] = deque()
        self._error: OpenDensityError | None = None
        self._changed = asyncio.Event()

    @property
    def receiving(self) -> bool:
        return self._receiving and self._error is None

    def receive(self) -> None:
        self._receiving = True
        self._started = asyncio.get_running_loop().time()

    def check(self) -> None:
        if self._error is not None:
            raise self._error

    def fail(self, error: OpenDensityError) -> None:
        """Terminate the measurement with a failure. The first failure is retained."""
        if self._error is None:
            self._error = error
            self._changed.set()

    def add_temperature(self, temperature: float) -> None:
        self._former.add_temperature(temperature)

    def add_density(self, density: float) -> None:
        elapsed = asyncio.get_running_loop().time() - self._started
        reading = self._former.add_density(density, elapsed)
        if reading is not None:
            self._queue.append(reading)
            self._changed.set()

    async def confirm(self, reply: asyncio.Future[bytes]) -> None:
        """Await the reply to Start Measurement.

        If the measurement fails beforehand, the method returns, and next() raises the failure after
        the readings already received have been returned.
        """
        reply.add_done_callback(lambda _: self._changed.set())
        while self._error is None and not reply.done():
            self._changed.clear()
            await self._changed.wait()
        if self._error is None and protocol.check_reply(reply.result(), 3)[2] == _NOT_STARTED:
            raise MeasurementError("The device did not start a measurement. Try again.")

    async def next(self) -> Reading:
        """Return the oldest reading that has not yet been returned."""
        while not self._queue:
            self.check()
            self._changed.clear()
            await self._changed.wait()
        return self._queue.popleft()
