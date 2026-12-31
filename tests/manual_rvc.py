"""Opt-in local A40 check. Run python -m tests.manual_rvc with VCClient v3 idle on 18889.

Reads an existing Leda fixture in memory. No Gemini, device streams or audio files are created.
Measures software handoff before the playback device, using 40 ms mono PCM16 at 24 kHz.
Each round interrupts a reply after feeding at least 600 ms, injects one stale frame,
then starts the measured 600 ms reply immediately after the route becomes ready.
"""

import asyncio
import json
import os
import wave
from pathlib import Path
from statistics import median
from time import monotonic

import numpy as np
from pipecat.frames.frames import (
    InterruptionFrame,
    LLMFullResponseStartFrame,
    StartFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from butler.playback import BLOCK_BYTES, RATE, Playback
from butler.rvc import VoiceClient

URL = "http://127.0.0.1:18889"
ROUNDS = 10
FRAME_SECONDS = BLOCK_BYTES / (RATE * 2)


def load_fixture():
    lab = Path(os.environ["LOCALAPPDATA"]) / "Butler" / "Voice" / "VoiceLab"
    model = json.loads((lab / "choices.json").read_text(encoding="utf8"))["ids"]["A40"]
    with wave.open(str(lab / "Leda_normal.wav"), "rb") as source:
        assert source.getparams()[:3] == (1, 2, RATE)
        pcm = source.readframes(RATE)
    assert len(pcm) == RATE * 2
    return model, pcm


def ms(seconds):
    return round(seconds * 1000, 2)


class Probe(Playback):
    def __init__(self):
        super().__init__(1, lambda: VoiceClient(URL), self.state_changed)
        self.ready = asyncio.Event()
        self.done = asyncio.Event()
        self.turn = 0
        self.leaks = 0
        self.interrupted = False
        self.first_pcm = self.first_voice = None
        self.cut_sent = 0

    def state_changed(self, state, model_id, reason):
        if state in ("active", "error"):
            self.ready.set()
        if state == "error":
            self.done.set()
            print("VCClient", reason, flush=True)

    async def feed(self, frame):
        frame.metadata["live_turn"] = self.turn
        await self.process_frame(frame, FrameDirection.DOWNSTREAM)

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        now = monotonic()
        if isinstance(frame, InterruptionFrame):
            self.cut_sent = now
        elif isinstance(frame, TTSStoppedFrame):
            self.done.set()
        elif isinstance(frame, TTSAudioRawFrame):
            if self.interrupted or frame.metadata["live_turn"] != self.turn:
                self.leaks += 1
                return
            self.first_pcm = self.first_pcm or now
            samples = np.frombuffer(frame.audio, dtype="<i2").astype(np.float64)
            # Identify the first 10 ms window above -40 dBFS. Report handoff
            # and the within-chunk offset separately from device latency.
            energy = np.mean(samples.reshape(-1, RATE // 100) ** 2, axis=1)
            active = np.flatnonzero(energy >= (32768 * 0.01) ** 2)
            if len(active) and self.first_voice is None:
                self.first_voice = now
                self.offset = int(active[0]) * 10

    async def wait_ready(self):
        if self.model_id:
            await asyncio.wait_for(self.ready.wait(), 20)
            assert self.state == "active"

    async def play(self, pcm, cut):
        self.turn += 1
        self.interrupted = False
        self.first_pcm = self.first_voice = None
        self.done.clear()
        await self.feed(LLMFullResponseStartFrame())
        start = monotonic()
        for i in range(len(pcm) // BLOCK_BYTES):
            await asyncio.sleep(max(0, start + i * FRAME_SECONDS - monotonic()))
            chunk = pcm[i * BLOCK_BYTES : (i + 1) * BLOCK_BYTES]
            await self.feed(TTSAudioRawFrame(chunk, RATE, 1))
            if cut and self.first_voice is not None and i >= 14:
                break
        if cut:
            assert self.first_voice is not None
            self.interrupted = True
            self.ready.clear()
            self.cut_start = monotonic()
            await self.feed(InterruptionFrame())
            assert self.cut_sent >= self.cut_start
            # A late fragment from the interrupted reply must be discarded.
            await self.feed(TTSAudioRawFrame(chunk, RATE, 1))
            await self.wait_ready()
            self.reopened = monotonic()
        else:
            await self.feed(TTSStoppedFrame())
            await asyncio.wait_for(self.done.wait(), 6)
            assert self.state != "error" and self.first_voice
            return {
                "first_pcm": ms(self.first_pcm - start),
                "first_voice_block": ms(self.first_voice - start),
                "offset_in_block": self.offset,
                "cut_forwarded": ms(self.cut_sent - self.cut_start),
                "reset_ready": ms(self.reopened - self.cut_start),
                "cut_to_next_voice_block": ms(self.first_voice - self.cut_start),
            }


async def measure(model, pcm):
    probe = Probe()
    results = []
    try:
        await probe.feed(StartFrame())
        if model:
            await probe.select(model)
            await probe.wait_ready()
        for _ in range(ROUNDS):
            await probe.play(pcm, cut=True)
            result = await probe.play(pcm[: 15 * BLOCK_BYTES], cut=False)
            print(model or "original", len(results) + 1, result, flush=True)
            results.append(result)
    finally:
        await probe.close()
    metrics = probe.metrics
    stats = {
        key: [round(median(row[key] for row in results), 3), max(row[key] for row in results)]
        for key in results[0]
    }
    stats.update(
        voice_failures=metrics.voice_failures,
        queue_drops=metrics.queue_drops,
        server_dropped_samples=metrics.server_dropped_samples,
        discarded=metrics.discarded_frames,
        leaks=probe.leaks,
        interruptions=metrics.interruptions,
    )
    print(model or "original", "median/max (ms)", json.dumps(stats), flush=True)
    assert metrics.interruptions == metrics.discarded_frames == ROUNDS
    assert not (
        metrics.voice_failures
        or metrics.queue_drops
        or metrics.server_dropped_samples
        or probe.leaks
    )


async def main():
    model, pcm = load_fixture()
    await measure(model, pcm)
    await measure("", pcm)


if __name__ == "__main__":
    asyncio.run(main())
