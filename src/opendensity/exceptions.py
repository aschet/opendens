# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Exceptions of the package, all derived from OpenDensityError."""

from __future__ import annotations

from collections.abc import Sequence

from opendensity._models import Reading

__all__ = [
    "AdjustmentMismatchError",
    "CommandError",
    "ConnectionFailedError",
    "ConnectionLostError",
    "DeviceBusyError",
    "DeviceNotFoundError",
    "MeasurementError",
    "OpenDensityError",
    "ProtocolError",
]

_STATUS_MEANINGS = {
    0: "Command executed",
    1: "Unknown command",
    3: "Wrong data format",
    4: "Device busy",
    6: "Command failed",
}


class OpenDensityError(Exception):
    """Base class of the exceptions of the package.

    The message of every exception is addressed to the user of a program. A causing exception is
    available as __cause__.

    The class itself is raised if a measurement was terminated by another operation.
    """


class DeviceNotFoundError(OpenDensityError):
    """No matching device was found within the timeout."""


class ConnectionFailedError(OpenDensityError):
    """The connection attempt failed.

    The device accepts one connection at a time.
    """


class ConnectionLostError(OpenDensityError):
    """The connection was lost, or the device is not connected."""


class ProtocolError(OpenDensityError):
    """Data received from the device cannot be interpreted.

    A message has an invalid format or cannot be decrypted.
    """


class MeasurementError(OpenDensityError):
    """A measurement did not yield the required readings.

    The device did not start the measurement, or the measurement mode yielded no result.

    Attributes:
        readings: Readings received until the measurement was aborted. Empty if none was received or
            the device did not start the measurement.

    """

    def __init__(self, message: str, readings: Sequence[Reading] = ()) -> None:
        """Store the message and the readings."""
        super().__init__(message)
        self.readings = tuple(readings)


class AdjustmentMismatchError(OpenDensityError):
    """The offset or gain read from the device differs from the written value."""


class CommandError(OpenDensityError):
    """The device reports that a command was not executed.

    Status codes: 1 unknown command, 3 wrong data format, 4 device busy, 6 command failed. The
    meaning of further values reported by the device is undefined.

    Attributes:
        command: Command code.
        status: Status code of the reply.
        meaning: Meaning of the status code.

    """

    command: int
    status: int
    meaning: str

    def __init__(self, command: int, status: int) -> None:
        """Initialise the exception with the command code and the status of the reply."""
        self.command = command
        self.status = status
        self.meaning = _STATUS_MEANINGS.get(status, "Undefined status")
        super().__init__(
            f"The device did not execute command 0x{command:02x}: {self.meaning.lower()} "
            f"(status {status}). Try again."
        )


class DeviceBusyError(CommandError):
    """The device is busy and has not executed a command (status 4).

    The command can be repeated.
    """
