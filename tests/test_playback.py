import asyncio

import pytest
from pipecat.frames.frames import (
    InputAudioRawFrame,
    InterruptionFrame,
    LLMFullResponseStartFrame,
    StartFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from butler.playback import BLOCK_BYTES, MAX_BLOCKS, Playback
from butler.rvc import VoiceClient


class Sink(Playback):
    def __init__(self, url=""):
        self.messages, self.frames = [], []
        self.changed = asyncio.Event()
        super().__init__(7, lambda: VoiceClient(url), self.notify)

    def notify(self, *args):
        self.messages.append(args)
        self.changed.set()

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        self.frames.append(frame)
        self.changed.set()

    async def send(self, frame, turn=1):
        frame.metadata["live_turn"] = turn
        await self.process_frame(frame, FrameDirection.DOWNSTREAM)

    def audio(self):
        return [frame for frame in self.frames if isinstance(frame, TTSAudioRawFrame)]

    async def until(self, predicate):
        async with asyncio.timeout(5):
            while not predicate():
                self.changed.clear()
                await self.changed.wait()


def pcm(data):
    return TTSAudioRawFrame(data, 24000, 1)


async def test_original_requires_live_reply_and_never_replays_after_interrupt_or_close():
    sink = Sink()
    await sink.send(LLMFullResponseStartFrame())
    await sink.send(InputAudioRawFrame(b"mic!", 16000, 1))
    await sink.send(pcm(b"one!"))
    await sink.send(InterruptionFrame())
    await sink.send(pcm(b"late"))
    await sink.send(LLMFullResponseStartFrame())
    await sink.send(pcm(b"late"))
    await sink.send(LLMFullResponseStartFrame(), 2)
    await sink.send(pcm(b"late"))
    await sink.send(TTSStoppedFrame(), 1)
    await sink.send(pcm(b"two!"), 2)
    await sink.close()
    await sink.send(pcm(b"late"), 2)
    assert [(f.metadata["call_id"], f.metadata["live_turn"], f.audio) for f in sink.audio()] == [
        (7, 1, b"one!"),
        (7, 2, b"two!"),
    ]
    assert sink.metrics.discarded_frames == 3
    assert sink.metrics.interruptions == 1
    assert len(sink.metrics.first_output_ms["original"]) == 2


@pytest.fixture
async def active(service):
    sink = Sink(service.url)
    await sink.send(StartFrame())
    await sink.select("voice-1")
    try:
        await sink.until(lambda: sink.state == "active")
        yield sink
    finally:
        await sink.close()
    assert service.peak == 1


async def test_voice_only_gets_model_pcm_and_flushes_tail(active, service):
    await active.send(LLMFullResponseStartFrame())
    await active.send(InputAudioRawFrame(b"mic!", 16000, 1))
    await active.send(pcm(b"bot!"))
    await active.send(TTSStoppedFrame())
    await active.until(lambda: isinstance(active.frames[-1], TTSStoppedFrame))
    assert len(active.audio()) == 1
    assert active.audio()[0].audio == service.pcm == b"bot!" + bytes(476)
    assert len(active.metrics.first_output_ms["rvc"]) == 1


async def test_interrupt_resets_socket_and_queues_new_turn_while_opening(active, service):
    service.frame = "hold"
    await active.send(LLMFullResponseStartFrame())
    await active.send(pcm(b"a" * 480))
    await asyncio.wait_for(service.has_pcm.wait(), 2)
    await active.send(InterruptionFrame())
    service.frame = None
    await active.send(pcm(b"late"))
    await active.send(LLMFullResponseStartFrame(), 2)
    await active.send(pcm(b"late"))
    await active.send(pcm(b"b" * 480), 2)
    await active.until(active.audio)
    assert service.sessions == 2
    assert [f.audio for f in active.audio()] == [b"b" * 480]


async def test_backpressure_and_switch_do_not_leak_old_turn(active, service):
    service.frame = "hold"
    await active.send(LLMFullResponseStartFrame())
    await active.send(pcm(b"x" * BLOCK_BYTES * (MAX_BLOCKS + 7)))
    assert active.metrics.queue_drops == 7
    await active.select("")
    await active.send(pcm(b"late"))
    await active.send(LLMFullResponseStartFrame(), 2)
    await active.send(pcm(b"new!"), 2)
    assert [f.audio for f in active.audio()] == [b"new!"]


async def test_voice_disconnect_pauses_until_explicit_retry(active, service):
    service.frame = "disconnect"
    await active.send(LLMFullResponseStartFrame())
    await active.send(pcm(b"old!"))
    await active.until(lambda: active.state == "error")
    assert isinstance(active.frames[-1], InterruptionFrame)
    await active.send(InterruptionFrame())
    await active.send(LLMFullResponseStartFrame(), 2)
    await active.send(pcm(b"stop"), 2)
    assert active.state == "error" and not active.audio()
    service.frame = None
    await active.select("voice-1")
    await active.until(lambda: active.state == "active")
    await active.send(pcm(b"late"), 2)
    await active.send(LLMFullResponseStartFrame(), 3)
    await active.send(pcm(b"b" * 480), 3)
    await active.until(active.audio)
    assert [f.audio for f in active.audio()] == [b"b" * 480]
