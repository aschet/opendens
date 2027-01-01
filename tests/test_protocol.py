# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Encryption, framing and replies, with reference ciphertexts for the serial number 12345678."""

from __future__ import annotations

import struct

import pytest

from opendensity import CommandError, DeviceBusyError, ProtocolError
from opendensity import _protocol as protocol

# Test vectors of the EasyDens Gen. 2 Bluetooth Protocol Specification, version 1.0.0,
# appendix A: https://github.com/aschet/ed-gen2-protocol/blob/v1.0.0/PROTOCOL.md#appendix-a-test-vectors
KEY = protocol.derive_key(b"12345678")

COMMANDS = [
    (protocol.Command.START_MEASUREMENT, "00", "a4f1877f5203d72536de47f761a52b89"),
    (protocol.Command.STOP_MEASUREMENT, "", "a3d034380d5a1d9a9c0d6b1c90fd7987"),
    (protocol.Command.SET_LED, "32", "0ffc5846a00a56fcfa10ca78ee9ba1d7"),
    (protocol.Command.SET_STANDBY, "2c01", "88f5acf1a3e623126a08dfd41a46ce1d"),
    (protocol.Command.READ_LED, "", "7d1fda1d47d138fa501e92ef23599be0"),
    (protocol.Command.READ_STANDBY, "", "9bf4d250c79ccb37538da17f89a28ff2"),
    (protocol.Command.READ_ADJUSTMENT, "", "7e92efb922f0f54c25da4fa03f5a8f6c"),
    (protocol.Command.WRITE_ADJUSTMENT, "000000000000803f", "c7863b933b2308ad07f240ea5392f118"),
    (protocol.Command.FACTORY_RESET, "", "4e38b5cec278839c1d6d887803206f97"),
]

REPLIES = [
    ("010001", "6e6bc917d6907557433cca9a39238875"),
    ("0f0032", "2c93c18dc2c3d8628dae90942a71b3ba"),
    ("10002c01", "84b050494618fcf1a3a8edbdfea77614"),
    ("1100000000000000803f", "894dd166a5fbd50dcb53904ecd0fb36f"),
]


def test_key() -> None:
    assert KEY == b"12345678123456781234567812345678"


@pytest.mark.parametrize("serial", [b"1234567", b"123456789", b"1234567\xff"])
def test_unexpected_serial_number(serial: bytes) -> None:
    with pytest.raises(ProtocolError):
        protocol.derive_key(serial)


@pytest.mark.parametrize(("command", "parameters", "ciphertext"), COMMANDS)
def test_command_vectors(command: protocol.Command, parameters: str, ciphertext: str) -> None:
    frame = protocol.encode_command(KEY, command, bytes.fromhex(parameters))
    assert frame.hex() == "8010" + ciphertext


@pytest.mark.parametrize(("plaintext", "ciphertext"), REPLIES)
def test_reply_vectors(plaintext: str, ciphertext: str) -> None:
    frame = bytes.fromhex("8010" + ciphertext)
    assert protocol.decode_reply(KEY, frame).hex() == plaintext


def test_density_vector() -> None:
    value = bytes.fromhex("c7d90eb8ffc90ee8c6273c381130751a")
    assert protocol.decrypt(KEY, value).hex() == "0de0853f"
    assert protocol.decode_value(KEY, value) == struct.unpack("<f", struct.pack("<f", 1.0459))[0]


@pytest.mark.parametrize(
    "frame",
    [
        b"",
        b"\x80",
        b"\x81\x10" + bytes(16),
        b"\x80\x0f" + bytes(16),
        b"\x80\x00",
        b"\x80\x0f" + bytes(15),
        b"\x80\x10" + bytes(16),  # fails the padding
    ],
)
def test_invalid_frames(frame: bytes) -> None:
    with pytest.raises(ProtocolError):
        protocol.decode_reply(KEY, frame)


def test_empty_plaintext_is_invalid() -> None:
    payload = protocol.encrypt(KEY, b"")
    with pytest.raises(ProtocolError):
        protocol.decode_reply(KEY, b"\x80\x10" + payload)


@pytest.mark.parametrize("plaintext", [b"abc", b"abcde"])
def test_measured_value_has_four_bytes(plaintext: bytes) -> None:
    with pytest.raises(ProtocolError):
        protocol.decode_value(KEY, protocol.encrypt(KEY, plaintext))


def test_status_precedes_length() -> None:
    with pytest.raises(CommandError) as caught:
        protocol.check_reply(b"\x11\x03", 10)
    error = caught.value
    assert (error.command, error.status, error.meaning) == (0x11, 3, "Wrong data format")
    assert not isinstance(error, DeviceBusyError)


def test_busy_device() -> None:
    with pytest.raises(DeviceBusyError, match="device busy") as caught:
        protocol.check_reply(b"\x05\x04", 2)
    assert (caught.value.command, caught.value.status) == (0x05, 4)


@pytest.mark.parametrize("status", [2, 5, 7, 200])
def test_undefined_status(status: int) -> None:
    assert CommandError(1, status).meaning == "Undefined status"


@pytest.mark.parametrize(("plaintext", "minimum"), [(b"\x0f", 3), (b"\x10\x00\x2c", 4)])
def test_short_reply(plaintext: bytes, minimum: int) -> None:
    with pytest.raises(ProtocolError):
        protocol.check_reply(plaintext, minimum)


@pytest.mark.parametrize("command", [0x05, 0x08, 0x09, 0x0A])
def test_status_of_a_failed_command(command: int) -> None:
    with pytest.raises(CommandError, match="command failed"):
        protocol.check_reply(bytes([command, 6]), 2)
