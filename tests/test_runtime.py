"""Exercise command races and the complete PCM path at the SDK and hardware boundaries."""

import asyncio
import json
from pathlib import Path

import pytest
from google.genai import live as sdk

from butler import live
from butler.metrics import CallMetrics
from butler.runtime import Runtime
from butler.settings import Settings
from tests.fake_live import FakePortAudio, FakeWebSocket


class Harness:
    def __init__(self):
        self.audio = FakePortAudio()
        self.wire = FakeWebSocket()
        self.events = asyncio.Queue()
        self.runtime = Runtime(lambda *event: self.events.put_nowait(event))

    async def expect(self, *match):
        async with asyncio.timeout(6):
            while True:
                event = await self.events.get()
                if event[: len(match)] == match:
                    return event
                if event[:2] == ("call", "error"):
                    pytest.fail(f"Unexpected error: {event[-1]}")


@pytest.fixture
async def app(service, monkeypatch, tmp_path):
    harness = Harness()
    monkeypatch.setattr(live.pyaudio, "PyAudio", lambda: harness.audio)
    monkeypatch.setattr(sdk, "ws_connect", harness.wire.connect)
    for key in ("GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Settings, "load", lambda: Settings("fake-secret", voice_url=service.url))
    save = CallMetrics.save
    monkeypatch.setattr(
        CallMetrics, "save", lambda self, failed: save(self, failed, tmp_path / "calls.jsonl")
    )
    await harness.runtime.refresh()
    assert not harness.audio.opened and not harness.wire.setups
    try:
        yield harness
    finally:
        await harness.runtime.shutdown()


async def test_requested_gemini_voice_reaches_live_setup(app, service, monkeypatch):
    settings = Settings("fake-secret", voice_url=service.url, gemini_voice="Aoede")
    monkeypatch.setattr(Settings, "load", lambda: settings)
    await app.runtime.refresh()
    await app.runtime.start(0, 1)
    await app.expect("call", "connected")
    (setup,) = app.wire.setups
    speech = setup["generationConfig"]["speechConfig"]
    assert speech["voice_config"]["prebuilt_voice_config"]["voice_name"] == "Aoede"


async def test_redial_interrupt_and_reconnect_hangup(app, tmp_path):
    await app.runtime.start(0, 1)
    await app.runtime.start(0, 1)
    await app.expect("call", "connecting")
    await app.expect("call", "connected")
    assert len(app.wire.setups) == 1
    await app.runtime.mute(True)
    await app.expect("muted", True)
    await app.runtime.mute(False)
    await app.expect("muted", False)
    app.wire.received.put_nowait(ConnectionError("offline"))
    await app.expect("call", "reconnecting")
    await app.runtime.hangup()
    await app.expect("call", "idle")
    assert len(app.wire.setups) == 1
    assert all(s["closed"] for s in app.audio.opened)
    await app.runtime.start(0, 1)
    await app.expect("call", "connected")
    await app.runtime.hangup()
    logs = (tmp_path / "calls.jsonl").read_text("utf-8")
    assert "fake-secret" not in logs and "offline" not in logs
    first, second = map(json.loads, logs.splitlines())
    assert first["call_id"] != second["call_id"]
    assert (first["reconnects"], second["reconnects"]) == (1, 0)
    assert len(app.wire.setups) == 2
    assert all(s["closed"] for s in app.audio.opened)


async def test_gemini_to_voice_to_speaker_and_recovery(app, service, tmp_path):
    await app.runtime.voice("voice-1")
    await app.expect("voice", "active")
    assert not app.audio.opened
    await app.runtime.start(0, 1)
    await app.expect("call", "connected")
    written = app.audio.written
    app.wire.output(b"x" * 960, turnComplete=True)
    await asyncio.wait_for(written.wait(), 3)
    assert app.audio.writes[0] == b"x" * 960
    assert service.pcm.startswith(b"x" * 960)
    service.frame = "disconnect"
    app.wire.output(b"y" * 960, turnComplete=True)
    await app.expect("voice", "error")
    await app.runtime.mute(True)
    await app.expect("muted", True)
    await app.runtime.voice("")
    await app.expect("voice", "original")
    written.clear()
    app.wire.output(b"z" * 960, turnComplete=True)
    await asyncio.wait_for(written.wait(), 3)
    await app.runtime.hangup()
    assert app.audio.writes[-1] == b"z" * 960
    assert b"y" * 960 not in app.audio.writes
    report = json.loads((tmp_path / "calls.jsonl").read_text("utf8"))
    measured = report["first_model_pcm_to_output_queue_ms"]
    assert len(measured["original"]) == len(measured["rvc"]) == 1
    assert report["voice_failures"] == 1
    assert service.peak == 1


async def test_end_before_start_task_and_missing_key_open_nothing(app, monkeypatch):
    await app.runtime.start(0, 1)
    await app.runtime.hangup()
    await app.expect("call", "idle")
    monkeypatch.setattr(Settings, "load", lambda: Settings(voice_url="invalid"))
    await app.runtime.refresh()
    await app.runtime.start(0, 1)
    await app.expect("key_available", False)
    await app.expect("call", "error")
    assert not app.audio.opened and not app.wire.setups


async def test_hangup_during_gemini_setup_closes_streams_and_never_sends_input(app):
    app.wire.hold_setup = True
    await app.runtime.start(0, 1)
    await asyncio.wait_for(app.wire.handshake.wait(), 5)
    await asyncio.wait_for(app.runtime.hangup(), 4)
    await app.expect("call", "idle")
    assert app.audio.terminated and all(s["closed"] for s in app.audio.opened)
    assert app.wire.sent.empty()
    assert app.wire.closed == 1


def test_gemini_voice_override_is_optional(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.delenv("BUTLER_GEMINI_VOICE", raising=False)
    assert Settings.load(path).gemini_voice == ""
    path.write_text("BUTLER_GEMINI_VOICE=   ", encoding="utf-8")
    assert Settings.load(path).gemini_voice == ""
    path.write_text("BUTLER_GEMINI_VOICE=Leda", encoding="utf-8")
    assert Settings.load(path).gemini_voice == "Leda"
    monkeypatch.setenv("BUTLER_GEMINI_VOICE", " Aoede ")
    assert Settings.load(path).gemini_voice == "Aoede"


def test_reloading_env_keeps_secrets_local(tmp_path: Path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert not Settings.load(path).api_key
    path.write_text("GOOGLE_API_KEY=a-secret", encoding="utf-8-sig")
    assert Settings.load(path).api_key == "a-secret"
    path.write_text("GOOGLE_API_KEY=changed", encoding="utf8")
    assert Settings.load(path).api_key == "changed"
    monkeypatch.setenv("GOOGLE_API_KEY", "env-secret")
    assert Settings.load(path).api_key == "env-secret"
    assert "env-secret" not in repr(Settings.load(path))
