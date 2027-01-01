# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Bluetooth interface of the device: UUIDs, commands, encryption and message format.

A command or reply is a frame that consists of the header 0x80, the length of the payload and the
payload. The payload is AES-256-CBC ciphertext with PKCS #7 padding and a zero initialisation
vector. The key is the serial number of 8 ASCII characters, repeated four times. The plaintext of a
command consists of the command code and the parameters, that of a reply of the command code, a
status and the data. Measured densities and temperatures are not framed; each value is the
ciphertext of a float32.

Specification: EasyDens Gen. 2 Bluetooth Protocol Specification, version 1.0.0, sections 4 to 8,
https://github.com/aschet/ed-gen2-protocol/blob/v1.0.0/PROTOCOL.md
"""

from __future__ import annotations

import struct
from enum import IntEnum

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from opendensity.exceptions import CommandError, DeviceBusyError, ProtocolError

MEASURING_SERVICE = "41500000-d278-11eb-b8bc-0242ac130003"
DENSITY = "41500001-d278-11eb-b8bc-0242ac130003"
TEMPERATURE = "41500002-d278-11eb-b8bc-0242ac130003"
REQUEST = "41500003-d278-11eb-b8bc-0242ac130003"
REPLY = "41500004-d278-11eb-b8bc-0242ac130003"
SERIAL_NUMBER = "00002a25-0000-1000-8000-00805f9b34fb"
SOFTWARE_REVISION = "00002a28-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"

FRAME_HEADER = 0x80
STATUS_BUSY = 4
# Status with which the device can reply to Set LED Brightness and Set Standby Time. The
# corresponding read command returns the new value.
STATUS_SETTING = 6
SERIAL_LENGTH = 8
FLOAT_LENGTH = 4


class Command(IntEnum):
    START_MEASUREMENT = 0x01
    STOP_MEASUREMENT = 0x02
    SET_LED = 0x05
    WRITE_ADJUSTMENT = 0x08
    SET_STANDBY = 0x09
    FACTORY_RESET = 0x0A
    READ_LED = 0x0F
    READ_STANDBY = 0x10
    READ_ADJUSTMENT = 0x11


_SETTINGS = (Command.SET_LED, Command.SET_STANDBY)


def _invalid(problem: str) -> ProtocolError:
    return ProtocolError(
        f"The data from the device cannot be interpreted: {problem}. "
        "Switch the device off and on and try again."
    )


def derive_key(serial: bytes) -> bytes:
    if len(serial) != SERIAL_LENGTH or not serial.isascii():
        raise _invalid(f"unexpected serial number '{serial.decode('ascii', 'replace')}'")
    return serial * 4


def _cipher(key: bytes) -> Cipher[modes.CBC]:
    # The zero initialisation vector is prescribed by the device.
    return Cipher(algorithms.AES(key), modes.CBC(bytes(16)))


def encrypt(key: bytes, plaintext: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    data = padder.update(plaintext) + padder.finalize()
    encryptor = _cipher(key).encryptor()
    return encryptor.update(data) + encryptor.finalize()


def decrypt(key: bytes, ciphertext: bytes) -> bytes:
    if not ciphertext:
        raise _invalid("empty ciphertext")
    try:
        decryptor = _cipher(key).decryptor()
        data = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        return unpadder.update(data) + unpadder.finalize()
    except ValueError as error:
        raise _invalid("decryption failed") from error


def encode_command(key: bytes, command: Command, parameters: bytes = b"") -> bytes:
    payload = encrypt(key, bytes([command]) + parameters)
    return bytes([FRAME_HEADER, len(payload)]) + payload


def decode_reply(key: bytes, frame: bytes) -> bytes:
    if len(frame) < 2 or frame[0] != FRAME_HEADER:
        raise _invalid("reply with unknown header")
    if frame[1] != len(frame) - 2:
        raise _invalid("reply with wrong length field")
    plaintext = decrypt(key, frame[2:])
    if not plaintext:
        raise _invalid("empty reply")
    return plaintext


def check_reply(plaintext: bytes, minimum_length: int) -> bytes:
    """Evaluate first the status and then the length of a reply."""
    if len(plaintext) < 2:
        raise _invalid("reply without status")
    command, status = plaintext[0], plaintext[1]
    if status != 0 and not (status == STATUS_SETTING and command in _SETTINGS):
        failure = DeviceBusyError if status == STATUS_BUSY else CommandError
        raise failure(command, status)
    if len(plaintext) < minimum_length:
        raise _invalid("reply is too short")
    return plaintext


def decode_value(key: bytes, value: bytes) -> float:
    plaintext = decrypt(key, value)
    if len(plaintext) != FLOAT_LENGTH:
        raise _invalid("measured value does not have a length of 4 bytes")
    result: float = struct.unpack("<f", plaintext)[0]
    return result
