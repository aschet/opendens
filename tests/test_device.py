# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Connection, commands and settings."""

from __future__ import annotations

import asyncio
import contextlib
import math
import struct

import pytest
from bleak.exc import BleakBluetoothNotAvailableError, BleakBluetoothNotAvailableReason

import opendensity
from fake import BATTERY, FakeDevice, now, run


async def connected() -> opendensity.Device:
    device = await opendensity.find()
    return await device.__aenter__()


def test_usage_example(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            assert (device.serial, device.firmware, device.battery) == (
                "12345678",
                "002.001.000",
                93,
            )
            result = await device.measure()
            assert result.density == pytest.approx(1.0416)
            async with contextlib.aclosing(device.measure_continuously()) as readings:
                async for reading in readings:
                    assert reading.temperature == pytest.approx(23.7)
                    break

    run(scenario())
    assert not easydens.connected


def test_order_of_the_connection(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.led()

    run(scenario())
    assert [event for _, event in easydens.events] == [
        "connect",
        "serial",
        "firmware",
        "battery",
        "notify 4",
        "notify 2",
        "notify 1",
        "notify 9",
        "write",
        "disconnect",
    ]
    assert easydens.events[-2][0] == pytest.approx(0.1)


@pytest.mark.parametrize("step", ["connect", "serial", "notify 4", "notify 1"])
def test_connection_failure(easydens: FakeDevice, step: str) -> None:
    easydens.failures = {step}
    with pytest.raises(
        opendensity.ConnectionFailedError, match="connection to the device"
    ) as caught:
        run(connected())
    assert str(caught.value.__cause__) == f"{step} failed"
    assert not easydens.connected


def test_connection_timeout(easydens: FakeDevice) -> None:
    easydens.errors["connect"] = TimeoutError()
    with pytest.raises(opendensity.ConnectionFailedError, match="switched on") as caught:
        run(connected())
    assert isinstance(caught.value.__cause__, TimeoutError)


def test_unexpected_serial_number(easydens: FakeDevice) -> None:
    easydens.serial = "123"
    with pytest.raises(opendensity.ConnectionFailedError, match="serial number"):
        run(connected())


def test_unavailable_bluetooth_is_passed_through(easydens: FakeDevice) -> None:
    reason = BleakBluetoothNotAvailableReason.POWERED_OFF
    easydens.errors["connect"] = BleakBluetoothNotAvailableError("off", reason)
    with pytest.raises(BleakBluetoothNotAvailableError):
        run(connected())


def test_optional_values(easydens: FakeDevice) -> None:
    easydens.failures = {"firmware", "battery"}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            assert (device.firmware, device.battery) == (None, None)

    run(scenario())


def test_battery_follows_notifications(easydens: FakeDevice) -> None:
    easydens.battery = 100

    async def scenario() -> None:
        async with await opendensity.find() as device:
            assert device.battery == 100
            easydens.notify(BATTERY, bytes([90]))
            easydens.notify(BATTERY, b"")
            assert device.battery == 90

    run(scenario())


def test_battery_without_notifications(easydens: FakeDevice) -> None:
    easydens.failures = {"notify 9"}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            assert device.battery == 93

    run(scenario())


def test_cancelled_connection_disconnects(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        task = asyncio.create_task(connected())
        await asyncio.sleep(0.05)
        assert easydens.connected
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    assert not easydens.connected


def test_reconnection_and_double_entry(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        device = await opendensity.find()
        for _ in range(2):
            async with device:
                with pytest.raises(RuntimeError):
                    await device.__aenter__()
                assert await device.led() == 50
        await device.__aexit__(None, None, None)

    run(scenario())


def test_delay_before_the_first_command(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.led()

    run(scenario())
    assert easydens.commands[0][0] == pytest.approx(0.1)


def test_methods_require_a_connection() -> None:
    async def scenario() -> None:
        device = await opendensity.find()
        for coroutine in (
            device.measure(),
            device.led(),
            device.set_led(opendensity.LedBrightness.LOW),
            device.standby(),
            device.set_standby(60),
            device.adjustment(),
            device.write_adjustment(0.0),
            device.factory_reset(),
            anext(device.measure_continuously()),
        ):
            with pytest.raises(opendensity.ConnectionLostError, match="not connected"):
                await coroutine

    run(scenario())


def test_settings(easydens: FakeDevice) -> None:
    easydens.offset = 0.0015

    async def scenario() -> None:
        async with await opendensity.find() as device:
            assert (await device.led(), await device.standby()) == (50, 300)
            for value, brightness in zip(opendensity.LedBrightness, (10, 50, 99), strict=True):
                await device.set_led(value)
                assert await device.led() == brightness
            for seconds in (60, 300, 600):
                await device.set_standby(seconds)
                assert await device.standby() == seconds
            adjustment = await device.adjustment()
            assert adjustment == opendensity.Adjustment(
                struct.unpack("<f", b"\xa6\x9b\xc4\x3a")[0], 1
            )

    run(scenario())


@pytest.mark.parametrize(
    ("method", "value"), [("set_led", opendensity.LedBrightness.LOW), ("set_standby", 600)]
)
def test_set_commands_await_their_reply(easydens: FakeDevice, method: str, value: object) -> None:
    easydens.reply_delay = 0.5

    async def scenario() -> None:
        async with await opendensity.find() as device:
            start = now()
            await getattr(device, method)(value)
            assert now() - start == pytest.approx(0.5)

    run(scenario())


def test_next_command_follows_a_missing_reply_after_a_delay(easydens: FakeDevice) -> None:
    easydens.muted = {0x0F}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            task = asyncio.create_task(device.led())
            await asyncio.sleep(0.5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await device.standby() == 300

    run(scenario())
    assert easydens.commands[1][0] - easydens.commands[0][0] == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("method", "value"),
    [
        ("set_led", 20),
        ("set_standby", 120),
        ("write_adjustment", math.nan),
        ("write_adjustment", math.inf),
        ("write_adjustment", 1e39),
    ],
)
def test_invalid_settings_are_not_transmitted(
    easydens: FakeDevice, method: str, value: object
) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            with pytest.raises(ValueError, match="must be"):
                await getattr(device, method)(value)

    run(scenario())
    assert easydens.commands == []


def test_write_adjustment_with_a_gain_of_one(easydens: FakeDevice) -> None:
    easydens.gain = 2.0

    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.write_adjustment(-0.0025)

    run(scenario())
    assert easydens.offset == pytest.approx(-0.0025)
    assert easydens.gain == 1.0


def test_factory_reset(easydens: FakeDevice) -> None:
    easydens.offset = 0.1

    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.factory_reset()
            assert easydens.connected

    run(scenario())
    assert easydens.offset == 0.0
    assert easydens.codes == [0x0A]


@pytest.mark.parametrize(
    ("method", "arguments", "code"),
    [
        ("led", (), 0x0F),
        ("standby", (), 0x10),
        ("adjustment", (), 0x11),
        ("write_adjustment", (0.0,), 0x08),
        ("factory_reset", (), 0x0A),
        ("set_led", (opendensity.LedBrightness.LOW,), 0x05),
        ("set_standby", (60,), 0x09),
    ],
)
def test_command_error(
    easydens: FakeDevice, method: str, arguments: tuple[object, ...], code: int
) -> None:
    easydens.statuses[code] = 4

    async def scenario() -> None:
        async with await opendensity.find() as device:
            with pytest.raises(opendensity.DeviceBusyError) as caught:
                await getattr(device, method)(*arguments)
            error = caught.value
            assert (error.command, error.status, error.meaning) == (code, 4, "Device busy")

    run(scenario())


@pytest.mark.parametrize(
    "frame", [b"\x81\x00", b"\x80\x05abc", b"\x80\x10" + bytes(16), b"\x80\x03abc"]
)
def test_invalid_reply(easydens: FakeDevice, frame: bytes) -> None:
    easydens.frames[0x0F] = frame

    async def scenario() -> None:
        async with await opendensity.find() as device:
            with pytest.raises(opendensity.ProtocolError):
                await device.led()

    run(scenario())


def test_short_reply(easydens: FakeDevice) -> None:
    easydens.plaintexts[0x10] = b"\x10\x00\x2c"

    async def scenario() -> None:
        async with await opendensity.find() as device:
            with pytest.raises(opendensity.ProtocolError, match="too short"):
                await device.standby()

    run(scenario())


def test_replies_without_waiting_call_are_ignored(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            easydens.notify("41500004-d278-11eb-b8bc-0242ac130003", b"invalid")
            easydens.reply(b"\x0f\x00\x0a")
            assert await device.led() == 50

    run(scenario())


def test_reply_to_another_command_is_ignored(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            asyncio.get_running_loop().call_later(0.01, easydens.reply, b"\x10\x00\x3c\x00")
            assert await device.led() == 50

    run(scenario())


def test_requests_are_serialised(easydens: FakeDevice) -> None:
    async def scenario() -> list[int]:
        async with await opendensity.find() as device:
            return list(await asyncio.gather(device.led(), device.standby(), device.led()))

    assert run(scenario()) == [50, 300, 50]
    times = [time for time, _ in easydens.commands]
    assert times[1] - times[0] == pytest.approx(easydens.reply_delay)


def test_no_time_limit_for_replies(easydens: FakeDevice) -> None:
    easydens.muted = {0x0F}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(3600):
                    await device.led()
            easydens.muted = set()
            assert await device.led() == 50

    run(scenario())


def test_connection_loss_while_awaiting_a_reply(easydens: FakeDevice) -> None:
    easydens.muted = {0x0F}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            asyncio.get_running_loop().call_later(1, easydens.drop)
            first = asyncio.create_task(device.led())
            second = asyncio.create_task(device.standby())
            for task in (first, second):
                with pytest.raises(opendensity.ConnectionLostError):
                    await task
            assert now() == pytest.approx(1.1)

    run(scenario())


@pytest.mark.parametrize("method", ["led", "set_led"])
def test_write_failure(easydens: FakeDevice, method: str) -> None:
    easydens.failures = {"write"}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            arguments = (opendensity.LedBrightness.LOW,) if method == "set_led" else ()
            with pytest.raises(opendensity.ConnectionLostError, match="could not be sent"):
                await getattr(device, method)(*arguments)

    run(scenario())


def test_unavailable_bluetooth_on_write(easydens: FakeDevice) -> None:
    reason = BleakBluetoothNotAvailableReason.POWERED_OFF
    easydens.errors["write"] = BleakBluetoothNotAvailableError("off", reason)

    async def scenario() -> None:
        async with await opendensity.find() as device:
            with pytest.raises(BleakBluetoothNotAvailableError):
                await device.led()

    run(scenario())


def test_cancellation_during_the_disconnection(easydens: FakeDevice) -> None:
    easydens.disconnect_delay = 1.0

    async def scenario() -> None:
        device = await connected()
        task = asyncio.create_task(device.__aexit__(None, None, None))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not easydens.connected

    run(scenario())


def test_cancelled_request_that_has_not_been_written(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            task = asyncio.create_task(device.led())
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await device.standby() == 300

    run(scenario())
    assert easydens.codes == [0x10]


def test_written_offset_is_verified(easydens: FakeDevice) -> None:
    easydens.plaintexts[0x11] = bytes([0x11, 0]) + struct.pack("<ff", 0.002, 1.0)

    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.write_adjustment(0.001)

    with pytest.raises(opendensity.AdjustmentMismatchError):
        run(scenario())
    assert easydens.codes == [0x08, 0x11]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("factory_reset", ()),
        ("set_led", (opendensity.LedBrightness.HIGH,)),
        ("write_adjustment", (0.001,)),
    ],
)
def test_command_cancelled_before_writing_is_not_sent(
    easydens: FakeDevice, name: str, arguments: tuple[object, ...]
) -> None:
    easydens.offset = 0.5
    easydens.muted.add(0x0F)

    async def scenario() -> None:
        async with await opendensity.find() as device:
            # Without a reply to the read, the next command is delayed by 2 s.
            unanswered = asyncio.ensure_future(device.led())
            await asyncio.sleep(0.1)
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.5):
                    await getattr(device, name)(*arguments)
            await asyncio.sleep(5)
            unanswered.cancel()

    run(scenario())
    assert easydens.codes == [0x0F]


def test_second_connection_attempt_is_refused_while_connecting(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        device = await opendensity.find()
        outcomes = await asyncio.gather(
            device.__aenter__(), device.__aenter__(), return_exceptions=True
        )
        assert [type(outcome) for outcome in outcomes] == [opendensity.Device, RuntimeError]
        await device.__aexit__()

    run(scenario())


def test_concurrent_writes_of_the_offset(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            await asyncio.gather(device.write_adjustment(0.001), device.write_adjustment(0.002))

    run(scenario())
    assert easydens.codes == [0x08, 0x11, 0x08, 0x11]


@pytest.mark.parametrize("turns", range(8))
def test_interval_after_stop_is_kept_by_a_concurrent_start(
    easydens: FakeDevice, turns: int
) -> None:
    easydens.reply_delay = 0.0

    async def scenario() -> None:
        async with await opendensity.find() as device:
            stream = device.measure_continuously()
            await anext(stream)

            async def other() -> None:
                for _ in range(turns):
                    await asyncio.sleep(0)
                await device.measure()

            task = asyncio.create_task(other())
            await stream.aclose()
            await task

    run(scenario())


def test_all_exceptions_are_exported() -> None:
    defined = {
        name
        for name, value in vars(opendensity.exceptions).items()
        if isinstance(value, type) and issubclass(value, opendensity.OpenDensityError)
    }
    assert defined == set(opendensity.exceptions.__all__) <= set(opendensity.__all__)


def test_missing_reply_blocks_other_commands_only_briefly(easydens: FakeDevice) -> None:
    easydens.muted.add(0x0F)

    async def scenario() -> None:
        async with await opendensity.find() as device:
            unanswered = asyncio.ensure_future(device.led())
            await asyncio.sleep(0.1)
            assert await device.standby() == 300
            assert not unanswered.done()
            unanswered.cancel()

    run(scenario())


def test_reset_during_a_write_of_the_offset(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            await asyncio.gather(device.write_adjustment(0.001), device.factory_reset())

    run(scenario())
    assert easydens.codes == [0x08, 0x11, 0x0A]


def test_connection_is_refused_while_disconnecting(easydens: FakeDevice) -> None:
    easydens.disconnect_delay = 1.0

    async def scenario() -> None:
        device = await connected()
        closing = asyncio.ensure_future(device.__aexit__())
        await asyncio.sleep(0.1)
        with pytest.raises(RuntimeError):
            await device.__aenter__()
        await closing
        async with device:
            assert await device.standby() == 300

    run(scenario())


def test_missing_reply_to_the_write_does_not_block_a_reset(easydens: FakeDevice) -> None:
    easydens.muted.add(0x08)

    async def scenario() -> None:
        async with await opendensity.find() as device:
            write = asyncio.ensure_future(device.write_adjustment(0.001))
            await asyncio.sleep(0.1)
            async with asyncio.timeout(10):
                await device.factory_reset()
            assert not write.done()
            write.cancel()

    run(scenario())
    assert easydens.codes == [0x08, 0x11, 0x0A]


def test_connection_lost_while_being_established(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        device = await opendensity.find()
        entering = asyncio.ensure_future(device.__aenter__())
        await asyncio.sleep(0.05)
        easydens.drop()
        with pytest.raises(opendensity.ConnectionFailedError, match="was lost"):
            await entering
        async with device:
            assert await device.standby() == 300

    run(scenario())


def test_settings_reported_with_status_6(easydens: FakeDevice) -> None:
    # The read command returns the new value although the write is answered with this status.
    easydens.statuses = {0x05: 6, 0x09: 6}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.set_led(opendensity.LedBrightness.HIGH)
            await device.set_standby(600)

    run(scenario())
    assert (easydens.led, easydens.standby) == (99, 600)
