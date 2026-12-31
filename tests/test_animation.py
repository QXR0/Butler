"""Software timing with an explicit sink clock, plus the full Pipecat path."""

import asyncio
from time import monotonic

import pytest

from butler.animation import Animation, Playout
from tests.test_runtime import app as app


def pcm(amplitude):
    return amplitude.to_bytes(2, "little", signed=True) * 480


def test_device_latency_noise_floor_tail_and_late_block():
    meter = Playout()
    for i in range(100):
        start = 10 + i * 0.02
        meter.written(0, pcm(60 if i < 90 else 4000), 24000, start, start + 0.02, 0.08)
    assert len(meter._levels) <= 80
    assert meter.sample(11.879) == (0, 0)
    assert meter.sample(11.881)[0] > 0.5
    assert meter.sample(12.15)[0] == 0
    meter.reset()
    meter.written(0, pcm(9000), 24000, 12, 12.02, 0)
    assert meter.sample(12.03) == (0, 0)


def test_burst_order_and_frame_timing_at_30_fps():
    meter = Playout()
    for i in range(50):
        meter.written(0, pcm(7000 if 8 <= i < 28 else 0), 24000, 1, 1, 0.06)
    active = [t for t in (1 + i / 30 for i in range(40)) if meter.sample(t)[0] > 0.04]
    assert 0 <= active[0] - 1.22 <= 1 / 30
    assert 0 <= active[-1] - 1.62 < 0.13
    assert meter.sample(1.98) == (0, 0)


def test_thinking_expires_and_never_overrides_audio_or_interruptions():
    meter = Playout()
    animation = Animation()
    animation.event("playout", meter)
    animation.event("reading", "capturing")
    assert animation.pose(True, False)[:2] == ("thinking", 0)
    assert animation.pose(True, False, monotonic() + 7)[:2] == ("listening", 0)
    now = monotonic()
    meter.written(0, pcm(9000), 24000, now, now, 0)
    assert animation.pose(True, True, now + 0.01)[0] == "speaking"
    assert animation.pose(False, False, now + 0.01)[1] == 0
    meter.reset()
    assert animation.pose(True, False) == ("listening", 0, "neutral")


@pytest.mark.parametrize("rvc", [False, True])
async def test_output_only_and_live_mute_interrupt_switch_hangup(app, rvc):
    if rvc:
        await app.runtime.voice("voice-1")
        await app.expect("voice", "active")
    await app.runtime.start(0, 1)
    _, meter = await app.expect("playout")
    await app.expect("call", "connected")
    assert meter.sample(monotonic()) == (0, 0)
    await app.runtime.mute(True)
    app.wire.output(pcm(5000) * 6)
    async with asyncio.timeout(3):
        while meter.sample(monotonic())[0] == 0:  # noqa: ASYNC110
            await asyncio.sleep(0.003)
    assert app.audio.writes
    await app.runtime.mute(False)
    gen = meter.generation
    app.wire.output(pcm(5000), interrupted=True)
    app.wire.output(pcm(5000), turnComplete=True)
    async with asyncio.timeout(2):
        while meter.generation == gen:  # noqa: ASYNC110
            await asyncio.sleep(0.005)
    assert meter.sample(monotonic()) == (0, 0)
    gen = meter.generation
    await app.runtime.voice("")
    assert meter.generation > gen
    await app.runtime.hangup()
    assert meter.sample(monotonic()) == (0, 0)


def test_thirty_minutes_of_virtual_playout_do_not_accumulate_or_drift():
    meter = Playout()
    speech, silence = pcm(4800), pcm(15)
    for index in range(30 * 60 * 50):
        now = 500 + index * 0.02
        if index % 3000 == 0:
            meter.reset()
        meter.written(
            meter.generation, speech if index % 50 < 30 else silence, 24000, now, now + 0.020, 0.08
        )
        opening, _ = meter.sample(now + 0.081)
        if index % 50 == 0:
            assert opening > 0.4
        elif index % 50 == 49:
            assert opening == 0
    assert len(meter._levels) <= 80
    assert abs(meter._levels[-1].end - 2300.08) < 0.001
