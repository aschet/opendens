# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Measurement modes, their termination and concurrency."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import itertools
import math
from collections.abc import Iterator, Sequence

import pytest

import opendensity
from fake import FakeDevice, Sample, collect, constant, now, run

START, STOP = 0x01, 0x02


def ramp(temperature: float = 20.0) -> Iterator[Sample]:
    """Densities 1, 2, 3, ..."""
    return ((temperature, float(number)) for number in itertools.count(1))


def mode(precise: bool) -> opendensity.MeasurementMode:
    return opendensity.PreciseMode() if precise else opendensity.FastMode()


def measure(precise: bool = False) -> opendensity.Reading:
    async def scenario() -> opendensity.Reading:
        async with await opendensity.find() as device:
            return (await device.measure(mode(precise))).readings[-1]

    return run(scenario())


def test_fast_measurement(easydens: FakeDevice) -> None:
    easydens.samples = lambda: [(20.0, math.nan), (20.5, 0.0), *itertools.islice(ramp(21.0), 20)]
    reading = measure()
    assert (reading.density, reading.temperature) == (1.0, 21.0)
    assert reading.time.utcoffset() is not None
    assert easydens.codes == [START, STOP]
    assert easydens.commands[0][1] == b"\x01\x00"


def test_reading_needs_a_temperature(easydens: FakeDevice) -> None:
    easydens.samples = lambda: [(None, 1.0), (math.nan, 2.0), (20.0, 3.0)]
    reading = measure()
    assert (reading.density, reading.temperature) == (3.0, 20.0)


def test_fast_measurement_with_a_number_of_readings(easydens: FakeDevice) -> None:
    easydens.samples = ramp

    async def scenario() -> float:
        async with await opendensity.find() as device:
            return (await device.measure(opendensity.FastMode(4))).density

    assert run(scenario()) == 4.0


def test_precise_measurement(easydens: FakeDevice) -> None:
    measure(precise=True)
    assert easydens.codes == [START, STOP]
    # First reading after 1 s, stable 10 s later.
    started = easydens.commands[0][0]
    assert easydens.commands[1][0] - started == pytest.approx(1 + 13 * 0.8)


def test_precise_measurement_waits_for_settling(easydens: FakeDevice) -> None:
    easydens.samples = lambda: itertools.chain(itertools.islice(ramp(), 30), constant(20.0, 30.0))
    reading = measure(precise=True)
    assert reading.density == 30.0


def test_unstable_precise_measurement(easydens: FakeDevice) -> None:
    easydens.samples = ramp
    with pytest.raises(opendensity.MeasurementError, match="no result within 300 s"):
        measure(precise=True)
    assert easydens.commands[1][0] - easydens.commands[0][0] == pytest.approx(300)
    assert easydens.codes == [START, STOP]


def test_limit_applies_between_readings(easydens: FakeDevice) -> None:
    easydens.interval = 200.0
    with pytest.raises(opendensity.MeasurementError, match="no result within 300 s"):
        measure(precise=True)
    assert easydens.commands[1][0] - easydens.commands[0][0] == pytest.approx(300)


@pytest.mark.parametrize("silent", ["no valid density", "no start reply"])
def test_limit_applies_without_any_reading(easydens: FakeDevice, silent: str) -> None:
    if silent == "no valid density":
        easydens.samples = lambda: constant(20.0, math.nan)
    else:
        easydens.samples = lambda: iter(())
        easydens.muted.add(START)

    async def scenario() -> None:
        async with await opendensity.find() as device, asyncio.timeout(60):
            await device.measure(max_duration=10)

    with pytest.raises(
        opendensity.MeasurementError, match="No reading was obtained within 10 s"
    ) as raised:
        run(scenario())
    assert raised.value.readings == ()
    assert easydens.codes == [START, STOP]


@pytest.mark.parametrize("precise", [False, True])
def test_measurement_not_started(easydens: FakeDevice, precise: bool) -> None:
    easydens.start_data = 0
    with pytest.raises(opendensity.MeasurementError, match="did not start"):
        measure(precise)
    assert easydens.codes == [START, STOP]


def test_start_with_error_status(easydens: FakeDevice) -> None:
    easydens.statuses[START] = 4
    with pytest.raises(opendensity.DeviceBusyError):
        measure()
    assert easydens.codes == [START, STOP]


def test_invalid_start_reply(easydens: FakeDevice) -> None:
    easydens.plaintexts[START] = b"\x01\x00"
    with pytest.raises(opendensity.ProtocolError):
        measure()


def test_readings_before_the_start_reply_are_retained(easydens: FakeDevice) -> None:
    easydens.samples = ramp
    easydens.reply_delay = 20.0

    async def scenario() -> None:
        async with await opendensity.find() as device:
            reading = await device.measure()
            assert reading.density == 1.0
            assert now() == pytest.approx(20.1)

    run(scenario())


def test_missing_start_reply_delays_commands_only_briefly(easydens: FakeDevice) -> None:
    easydens.muted = {START}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            task = asyncio.create_task(device.measure())
            await asyncio.sleep(1)
            assert await device.led() == 50
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    run(scenario())
    assert easydens.codes == [START, 0x0F, STOP]
    assert easydens.commands[1][0] - easydens.commands[0][0] == pytest.approx(2.0)


def test_commands_wait_for_the_reply_to_the_stop(easydens: FakeDevice) -> None:
    easydens.reply_delay = 0.5

    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.measure()
            await device.led()

    run(scenario())
    assert easydens.codes == [START, STOP, 0x0F]
    assert easydens.commands[2][0] - easydens.commands[1][0] == pytest.approx(0.5)


@pytest.mark.parametrize("value", [bytes(16), b"short"])
@pytest.mark.parametrize("channel", [0, 1])
def test_invalid_measured_value(easydens: FakeDevice, value: bytes, channel: int) -> None:
    sample: list[float | bytes] = [20.0, 1.0]
    sample[channel] = value
    easydens.samples = lambda: [(sample[0], sample[1])]
    with pytest.raises(opendensity.ProtocolError):
        measure()
    assert easydens.codes == [START, STOP]


def test_values_outside_a_measurement_are_ignored(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            easydens.notify("41500001-d278-11eb-b8bc-0242ac130003", b"invalid")
            await device.measure()
            easydens.notify("41500002-d278-11eb-b8bc-0242ac130003", b"invalid")

    run(scenario())


def test_interval_between_stop_and_start(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.measure()
            await device.measure()

    run(scenario())
    (stop, _), (start, _) = easydens.commands[1], easydens.commands[2]
    assert start - stop == pytest.approx(0.5)


def test_interval_applies_across_connections(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        device = await opendensity.find()
        for _ in range(2):
            async with device:
                await device.measure()

    run(scenario())
    assert easydens.commands[2][0] - easydens.commands[1][0] >= 0.5


def test_without_a_time_limit_a_measurement_remains_pending(easydens: FakeDevice) -> None:
    easydens.samples = lambda: []

    async def scenario() -> None:
        async with await opendensity.find() as device:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(3600):
                    await device.measure(opendensity.PreciseMode(), max_duration=None)

    run(scenario())
    assert easydens.codes == [START, STOP]


def test_all_readings_reach_a_slow_consumer(easydens: FakeDevice) -> None:
    easydens.samples = ramp

    async def scenario() -> list[float]:
        densities: list[float] = []
        async with (
            await opendensity.find() as device,
            contextlib.aclosing(device.measure_continuously()) as readings,
        ):
            async for reading in readings:
                densities.append(reading.density)
                await asyncio.sleep(5)
                if len(densities) == 20:
                    break
        return densities

    assert run(scenario()) == [float(number) for number in range(1, 21)]


def test_readings_start_on_the_first_iteration(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            first = device.measure_continuously()
            await anext(first)
            second = device.measure_continuously()
            await asyncio.sleep(1)
            assert easydens.codes == [START]
            await anext(second)
            assert easydens.codes == [START, STOP, START]

    run(scenario())


@pytest.mark.parametrize("operation", ["measure", "readings", "write_adjustment", "exit"])
def test_termination_by_another_operation(easydens: FakeDevice, operation: str) -> None:
    easydens.samples = lambda: ((20.0, 0.998 + 0.0 * n) for n in itertools.count())

    async def terminate(device: opendensity.Device) -> None:
        if operation == "exit":
            await device.__aexit__(None, None, None)
        elif operation == "readings":
            await anext(device.measure_continuously())
        elif operation == "write_adjustment":
            await device.write_adjustment(0.0)
        else:
            await getattr(device, operation)()

    async def scenario() -> int:
        received: list[opendensity.Reading] = []
        async with await opendensity.find() as device:
            readings = device.measure_continuously()
            await anext(readings)
            await asyncio.sleep(4)
            await terminate(device)
            with pytest.raises(opendensity.OpenDensityError, match="terminated") as caught:
                await collect(readings, received)
            assert type(caught.value) is opendensity.OpenDensityError
        return len(received)

    assert run(scenario()) == 4
    assert easydens.codes[:2] == [START, STOP]


def test_terminated_call(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            first = asyncio.create_task(device.measure(opendensity.PreciseMode()))
            await asyncio.sleep(5)
            second = await device.measure()
            assert second.density == pytest.approx(1.0416)
            with pytest.raises(opendensity.OpenDensityError, match="terminated"):
                await first

    run(scenario())
    assert easydens.codes == [START, STOP, START, STOP]


def test_termination_before_the_start(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            await device.measure()
            first = asyncio.create_task(device.measure())
            await asyncio.sleep(0.1)
            await device.write_adjustment(0.0)
            with pytest.raises(opendensity.OpenDensityError, match="terminated"):
                await first

    run(scenario())
    assert easydens.codes == [START, STOP, 0x08, 0x11]


def test_termination_before_the_start_reply(easydens: FakeDevice) -> None:
    easydens.muted = {START}

    async def scenario() -> None:
        async with await opendensity.find() as device:
            first = asyncio.create_task(device.measure())
            await asyncio.sleep(1)
            await device.write_adjustment(0.0)
            with pytest.raises(opendensity.OpenDensityError, match="terminated"):
                await first

    run(scenario())
    assert easydens.codes == [START, STOP, 0x08, 0x11]


def test_commands_do_not_terminate(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with (
            await opendensity.find() as device,
            contextlib.aclosing(device.measure_continuously()) as readings,
        ):
            await anext(readings)
            await device.led()
            await device.set_led(opendensity.LedBrightness.LOW)
            await device.standby()
            await device.set_standby(60)
            await device.adjustment()
            await device.factory_reset()
            await anext(readings)
            assert STOP not in easydens.codes

    run(scenario())


def test_break_stops_on_finalisation(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            async for _ in device.measure_continuously():
                break
            gc.collect()
            await asyncio.sleep(1)
            assert easydens.codes == [START, STOP]

    run(scenario())
    assert easydens.codes == [START, STOP]


@pytest.mark.parametrize("next_operation", ["measure", "exit"])
def test_break_stops_at_the_latest_then(easydens: FakeDevice, next_operation: str) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            readings = device.measure_continuously()  # The reference prevents finalisation.
            async for _ in readings:
                break
            await asyncio.sleep(3)
            assert easydens.codes == [START]
            if next_operation == "measure":
                await device.measure()
                assert easydens.codes == [START, STOP, START, STOP]
        assert easydens.codes[1] == STOP
        await readings.aclose()

    run(scenario())
    assert easydens.codes.count(STOP) == easydens.codes.count(START)
    assert easydens.events[-1][1] == "disconnect"


def test_aclosing_stops_at_once(easydens: FakeDevice) -> None:
    async def scenario() -> None:
        async with await opendensity.find() as device:
            async with contextlib.aclosing(device.measure_continuously()) as readings:
                async for _ in readings:
                    break
            assert easydens.codes == [START, STOP]

    run(scenario())


def test_unclosed_generator_at_the_end_of_the_event_loop(easydens: FakeDevice) -> None:
    held: list[object] = []

    async def scenario() -> None:
        async with await opendensity.find() as device:
            readings = device.measure_continuously()
            held.append(readings)
            await anext(readings)

    run(scenario())
    assert easydens.codes == [START, STOP]


@pytest.mark.parametrize("delay", [0.0, 0.5, 2.0])
def test_cancellation_stops(easydens: FakeDevice, delay: float) -> None:
    easydens.samples = ramp

    async def scenario() -> None:
        async with await opendensity.find() as device:
            task = asyncio.create_task(device.measure(opendensity.PreciseMode()))
            await asyncio.sleep(delay)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(1)
            assert easydens.codes in ([START, STOP], [])

    run(scenario())
    if delay:
        assert easydens.codes == [START, STOP]


@pytest.mark.parametrize("precise", [False, True])
def test_connection_loss(easydens: FakeDevice, precise: bool) -> None:
    easydens.samples = lambda: []

    async def scenario() -> None:
        async with await opendensity.find() as device:
            asyncio.get_running_loop().call_later(5, easydens.drop)
            with pytest.raises(opendensity.ConnectionLostError):
                await device.measure(mode(precise))

    run(scenario())
    assert easydens.codes == [START]


def test_connection_loss_delivers_received_readings(easydens: FakeDevice) -> None:
    easydens.samples = ramp

    async def scenario() -> int:
        received: list[opendensity.Reading] = []
        async with await opendensity.find() as device:
            readings = device.measure_continuously()
            await anext(readings)
            await asyncio.sleep(4)
            easydens.drop()
            with pytest.raises(opendensity.ConnectionLostError):
                await collect(readings, received)
        return len(received)

    assert run(scenario()) == 4


def test_failure_of_the_start_command(easydens: FakeDevice) -> None:
    easydens.failures = {"write"}
    with pytest.raises(opendensity.ConnectionLostError):
        measure()


def test_result_is_kept_if_the_stop_command_fails(easydens: FakeDevice) -> None:
    def mode(
        readings: Sequence[opendensity.Reading],
    ) -> opendensity.MeasurementResult | None:
        # Every command after the result fails.
        easydens.failures.add("write")
        return opendensity.MeasurementResult.from_latest(readings)

    async def scenario() -> None:
        async with await opendensity.find() as device:
            assert (await device.measure(mode)).density == pytest.approx(1.0416)

    run(scenario())
