"""Exercise the installed SDK, service, pipeline and transports without a network or mic."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from google.genai import live as sdk
from pipecat.frames.frames import (
    InterruptionFrame,
    LLMFullResponseStartFrame,
    TTSAudioRawFrame,
)
from pipecat.processors.frame_processor import FrameProcessor

from butler import live


class Probe(FrameProcessor):
    def __init__(self):
        super().__init__(enable_direct_mode=True)
        self.turns, self.audio = [], []
        self.interrupted = asyncio.Event()

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self.turns.append(frame.metadata["live_turn"])
        if isinstance(frame, TTSAudioRawFrame):
            self.audio.append((frame.metadata["live_turn"], frame.audio))
        if isinstance(frame, InterruptionFrame):
            self.interrupted.set()
        await self.push_frame(frame, direction)


class FakePortAudio:
    def __init__(self):
        self.opened, self.writes = [], []
        self.terminated = self.disconnected = self.fail_open = False

    def open(self, **kwargs):
        self.opened.append(kwargs)
        if self.fail_open:
            raise OSError("device missing")
        if "input" in kwargs:
            self.callback = kwargs["stream_callback"]
        return SimpleNamespace(
            start_stream=lambda: None,
            get_input_latency=lambda: 0.02,
            stop_stream=lambda: None,
            is_active=lambda: not self.disconnected,
            write=self.writes.append,
            close=lambda: kwargs.update(closed=True),
        )

    def terminate(self):
        self.terminated = True

    def get_format_from_width(self, width):
        return width

    def get_device_count(self):
        return 2

    def get_device_info_by_index(self, index):
        return {
            "index": index,
            "hostApi": 0,
            "name": ["麦克风", "耳机"][index],
            "maxInputChannels": 1 - index,
            "maxOutputChannels": index,
        }

    def get_host_api_info_by_index(self, index):
        return {"name": "MME"}

    def get_default_input_device_info(self):
        return self.get_device_info_by_index(0)

    def get_default_output_device_info(self):
        return self.get_device_info_by_index(1)


class FakeWebSocket:
    def __init__(self):
        self.received = asyncio.Queue()
        self.sent = asyncio.Queue()
        self.setups = []
        self.closed = 0
        self.refusal = None

    @asynccontextmanager
    async def connect(self, uri, **kwargs):
        assert "BidiGenerateContent" in uri
        if self.refusal:
            raise self.refusal
        try:
            yield self
        finally:
            self.closed += 1

    async def recv(self, **kwargs):
        value = await self.received.get()
        if isinstance(value, Exception):
            raise value
        return json.dumps(value).encode()

    async def send(self, data):
        msg = json.loads(data)
        if "setup" in msg:
            self.setups.append(msg["setup"])
            self.received.put_nowait({"setupComplete": {"sessionId": "mock"}})
        else:
            self.sent.put_nowait(msg)

    async def close(self):
        pass

    def output(self, data, **extra):
        blob = {"data": base64.b64encode(data).decode(), "mimeType": "audio/pcm;rate=24000"}
        self.received.put_nowait(
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": blob}]}, **extra}}
        )


@pytest.fixture
def rig(monkeypatch):
    audio, wire, probe = FakePortAudio(), FakeWebSocket(), Probe()
    monkeypatch.setattr(live.pyaudio, "PyAudio", lambda: audio)
    monkeypatch.setattr(sdk, "ws_connect", wire.connect)
    for key in ("GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    ready, reconnecting = asyncio.Event(), asyncio.Event()
    call = live.LiveCall(
        api_key="offline-key",
        model="models/gemini-live-1",
        input_id=0,
        output_id=1,
        processor=probe,
        on_connected=ready.set,
        on_status=lambda status: reconnecting.set(),
    )
    return SimpleNamespace(
        audio=audio, wire=wire, probe=probe, call=call, ready=ready, reconnecting=reconnecting
    )


@asynccontextmanager
async def connected(rig):
    job = asyncio.create_task(rig.call.run())
    try:
        await asyncio.wait_for(rig.ready.wait(), 4)
        yield
    finally:
        await rig.call.stop()
        await asyncio.wait_for(job, 4)


def test_enumeration_opens_no_streams(rig):
    assert live.list_devices() == ([(0, "麦克风 · MME #0")], [(1, "耳机 · MME #1")])
    assert not rig.audio.opened and rig.audio.terminated


async def test_real_sdk_handshake_and_muting(rig):
    async with connected(rig):
        (setup,) = rig.wire.setups
        assert setup["model"] == "models/gemini-live-1"
        assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
        assert setup["generationConfig"]["speechConfig"]["language_code"] == "zh-Hans"
        assert setup["contextWindowCompression"] == {"sliding_window": {}}
        assert "sessionResumption" in setup
        assert "inputAudioTranscription" not in setup
        assert "outputAudioTranscription" not in setup
        await asyncio.sleep(0.04)
        rig.audio.callback(b"a" * 640, 320, None, 0)
        rig.call.set_muted(True)
        rig.audio.callback(b"b" * 640, 320, None, 0)
        rig.call.set_muted(False)
        await asyncio.sleep(0.04)
        rig.audio.callback(b"c" * 640, 320, None, 0)
        sent = await asyncio.wait_for(rig.wire.sent.get(), 1)
        blob = sent["realtime_input"]["audio"]
        assert blob.get("mimeType", blob.get("mime_type")) == "audio/pcm;rate=16000"
        assert base64.b64decode(blob["data"]) == b"c" * 640
    assert rig.audio.terminated and all(s["closed"] for s in rig.audio.opened)
    assert rig.wire.closed == 1


async def test_interrupted_queued_and_late_audio_never_replays(rig):
    async with connected(rig):
        rig.wire.output(b"A" * 9600)
        rig.wire.output(b"B" * 960, interrupted=True)
        rig.wire.output(b"C" * 960)
        rig.wire.received.put_nowait({"serverContent": {"turnComplete": True}})
        rig.wire.output(b"D" * 960, turnComplete=True)
        await asyncio.wait_for(rig.probe.interrupted.wait(), 1)
        async with asyncio.timeout(1):
            while not rig.audio.writes:
                await asyncio.sleep(0.01)
        assert rig.probe.turns == [1, 2]
        assert rig.probe.audio == [(1, b"A" * 9600), (2, b"D" * 960)]
        assert rig.audio.writes == [b"D" * 960]


async def test_connection_restored_without_reopening_mic(rig):
    async with connected(rig):
        rig.ready.clear()
        rig.wire.received.put_nowait(
            {"sessionResumptionUpdate": {"resumable": True, "newHandle": "resume-1"}}
        )
        rig.wire.received.put_nowait(ConnectionError("offline"))
        await asyncio.wait_for(rig.reconnecting.wait(), 1)
        await asyncio.wait_for(rig.ready.wait(), 2)
        assert rig.wire.setups[1]["sessionResumption"]["handle"] == "resume-1"
        assert len(rig.audio.opened) == 2
    assert rig.wire.closed == 2 and rig.audio.terminated


async def test_hangup_wins_over_reconnect_and_duplicate_start(rig):
    async with connected(rig):
        await rig.call.run()
        rig.wire.received.put_nowait(ConnectionError("offline"))
        await asyncio.wait_for(rig.reconnecting.wait(), 1)
    await rig.call.run()
    assert len(rig.wire.setups) == 1 and len(rig.audio.opened) == 2
    assert rig.audio.terminated


@pytest.mark.parametrize(
    ("reason", "hint"),
    [("401 key offline-key", "鉴权"), ("model unavailable", "模型"), ("429", "配额")],
)
async def test_auth_model_quota_fail_closed_and_redacted(rig, reason, hint):
    rig.wire.refusal = ValueError(reason)
    with pytest.raises(live.LiveError, match=hint) as caught:
        await asyncio.wait_for(rig.call.run(), 4)
    assert "offline-key" not in str(caught.value)
    assert not rig.ready.is_set() and rig.audio.terminated


async def test_unplug_device_stops_call(rig):
    job = asyncio.create_task(rig.call.run())
    await asyncio.wait_for(rig.ready.wait(), 4)
    rig.audio.disconnected = True
    with pytest.raises(live.LiveError, match="设备"):
        await asyncio.wait_for(job, 3)
    assert rig.audio.terminated


async def test_open_device_failure(rig):
    rig.audio.fail_open = True
    with pytest.raises(live.LiveError, match="设备"):
        await asyncio.wait_for(rig.call.run(), 4)
    assert not rig.ready.is_set() and rig.audio.terminated


async def test_hangup_before_run_opens_nothing(rig):
    await rig.call.stop()
    await rig.call.run()
    assert not rig.audio.opened and not rig.wire.setups


async def test_bounded_retries_release_devices(rig):
    job = asyncio.create_task(rig.call.run())
    await asyncio.wait_for(rig.ready.wait(), 4)
    rig.wire.refusal = ConnectionError("offline")
    rig.wire.received.put_nowait(ConnectionError("offline"))
    with pytest.raises(live.LiveError, match="网络"):
        await asyncio.wait_for(job, 4)
    assert rig.reconnecting.is_set()
    assert len(rig.wire.setups) == 1 and len(rig.audio.opened) == 2
    assert rig.audio.terminated


async def test_no_key_no_capture(rig):
    rig.call.api_key = ""
    with pytest.raises(live.LiveError, match="GOOGLE_API_KEY"):
        await rig.call.run()
    assert not rig.audio.opened and not rig.wire.setups
