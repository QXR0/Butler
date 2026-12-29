"""Wire tests against a local server implementing the VCClient v3 API v1 subset."""

import asyncio
import struct

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

from butler.rvc import VoiceClient, VoiceError

_HEADER = "u32 seq, u32 n_samples, u64 input_end, u64 dropped (little endian, 24 bytes), then PCM"
_ROUTE = {"input": "ws", "output": "ws", "monitor_device": None}


class LocalVoice:
    def __init__(self):
        self.models = [{"id": "voice-1", "name": "音色一"}, {"version": "v1"}]
        self.route = {}
        self.hello = None
        self.ready = {}
        self.status = {"state": "stopped", "model": None, "ws": None}
        self.override = {}
        self.starts = self.stops = self.sessions = self.active = self.peak = 0
        self.passthrough = False
        self.frame = None
        self.pcm = bytearray()
        self.hold_start = asyncio.Event()
        self.hold_start.set()
        self.starting = asyncio.Event()

    async def rest(self, req):
        path = req.match_info["path"]
        if (req.method, path) == ("GET", "models"):
            return web.json_response({"models": self.models})
        if (req.method, path) == ("GET", "status"):
            return web.json_response(self.status)
        assert int(req.query["wait_ms"]) > 0
        response = {"settled": True}
        if (req.method, path) == ("PUT", "route"):
            self.route = await req.json()
            response["route"] = self.route
        elif (req.method, path) == ("POST", "models/voice-1/select"):
            self.status["model"] = response["selected"] = "voice-1"
            response["settings"] = {"global": {"passthrough": self.passthrough}}
        elif (req.method, path) == ("POST", "start"):
            self.starts += 1
            self.starting.set()
            self.status.update(
                state="running",
                route=self.route,
                engine={
                    "model": "voice-1",
                    "in_sample_rate": 24000,
                    "out_sample_rate": 24000,
                    "chunk_sec": 0.01,
                    "latency_sec": 0.005,
                },
                ws={"session": self.sessions, "in_sample_rate": 24000, "out_sample_rate": 24000},
            )
            self.status.update(self.override)
            await self.hold_start.wait()
        elif (req.method, path) == ("POST", "stop"):
            self.stops += 1
            self.status.update(state="stopped", ws=None)
        else:
            raise web.HTTPNotFound()
        return web.json_response({**response, "status": self.status})

    async def audio(self, req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.sessions += 1
        try:
            first = await ws.receive()
            if first.type != WSMsgType.TEXT:
                return ws
            self.hello = first.json()
            await ws.send_json(
                {
                    "type": "ready",
                    "session": self.sessions,
                    "frame_header": _HEADER,
                    "sample_rate": 24000,
                    "out_sample_rate": 24000,
                    "format": "i16",
                    "out_format": "i16",
                    "state": "stopped",
                    "route": self.route,
                    "chunk_sec": 0.01,
                    **self.ready,
                }
            )
            seq, buffered = 0, bytearray()
            async for msg in ws:
                assert msg.type == WSMsgType.BINARY
                self.pcm.extend(msg.data)
                buffered.extend(msg.data)
                if self.frame == "disconnect":
                    break
                if self.frame == "error":
                    await ws.send_json({"type": "error", "message": "private response"})
                elif isinstance(self.frame, bytes):
                    await ws.send_bytes(self.frame)
                elif self.frame == "hold":
                    continue
                elif len(buffered) >= 480:
                    assert len(buffered) == 480
                    header = struct.pack("<IIQQ", seq, 240, (seq + 1) * 240, 0)
                    await ws.send_bytes(header + bytes(buffered))
                    buffered.clear()
                    seq += 1
            return ws
        finally:
            self.active -= 1
            await ws.close()


@pytest.fixture
async def service():
    fake = LocalVoice()
    app = web.Application()
    app.router.add_route("*", "/api/v1/{path:.*}", fake.rest)
    app.router.add_get("/ws/audio", fake.audio)
    async with TestServer(app, host="127.0.0.1", shutdown_timeout=0.2) as server:
        fake.url = str(server.make_url("/"))
        try:
            yield fake
        finally:
            fake.hold_start.set()


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.2:18888",
        "http://localhost.evil",
        "http://localhost@external/",
        "http://127.0.0.1:99999",
        "http://127.0.0.1/../../",
        "http://[::2]",
        "http://127.0.0.1:?token=secret",
    ],
)
def test_reject_non_loopback_or_malformed_address(url):
    with pytest.raises(VoiceError, match="本机"):
        VoiceClient(url)


async def test_local_audio_route_framing_and_tail_padding(service, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("WS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    client = VoiceClient(service.url)
    assert await client.list_models() == [("voice-1", "音色一")]
    await client.open("voice-1")
    assert service.route == _ROUTE
    assert service.hello == {
        "type": "hello",
        "sample_rate": 24000,
        "out_sample_rate": 24000,
        "channels": 1,
        "format": "i16",
        "out_format": "i16",
    }
    assert client.chunk_samples == 240
    audio = b"\x05\x00" * 210

    async def read_two():
        return [await client.receive(), await client.receive()]

    receiver = asyncio.create_task(read_two())
    await client.send(audio)
    await client.flush()
    frames = await asyncio.wait_for(receiver, 2)
    assert frames == [(audio + bytes(60), 24000), (bytes(480), 24000)]
    assert service.pcm == audio + bytes(540)
    assert client.input_end == client.sent_samples == 480
    assert client.dropped_samples == 0
    await client.close()
    await client.close()
    assert service.stops == 1


async def test_new_connection_loses_previous_samples_and_resets_sequence(service):
    client = VoiceClient(service.url)
    await client.open("voice-1")
    await client.send(b"\x03\x00" * 122)
    await client.open("voice-1")
    assert client.sent_samples == client.input_end == 0
    await client.send(b"\x02\x00" * 240)
    assert await client.receive() == (b"\x02\x00" * 240, 24000)
    await client.close()
    assert service.peak == 1
    assert service.sessions == service.stops == 2


async def test_no_model_or_occupied_service_does_not_change_settings(service):
    client = VoiceClient(service.url)
    with pytest.raises(VoiceError, match="导入"):
        await client.open("no-such-model")
    service.status["state"] = "running"
    with pytest.raises(VoiceError, match="使用中"):
        await client.open("voice-1")
    assert service.sessions == service.starts == service.stops == 0


@pytest.mark.parametrize(
    "invalid",
    [
        {"out_format": "f32"},
        {"out_sample_rate": 48000},
        {"channels": 2},
        {"frame_header": "unknown"},
        {"route": dict(_ROUTE, input="mic")},
        {"route": dict(_ROUTE, output="speaker")},
        {"route": dict(_ROUTE, monitor_device="device")},
        {"type": "error", "message": "private response"},
    ],
)
async def test_reject_bad_handshake_without_start(service, invalid):
    service.ready.update(invalid)
    client = VoiceClient(service.url)
    with pytest.raises(VoiceError) as error:
        await client.open("voice-1")
    assert "private" not in str(error.value)
    assert service.starts == service.stops == 0


@pytest.mark.parametrize(
    "bad_status",
    [
        {"model": "wrong"},
        {"engine": None},
        {"state": "error"},
        {"route": dict(_ROUTE, output="speaker")},
        {"monitor_device": "other"},
        {"ws": None},
    ],
)
async def test_verify_applied_configuration_and_clean_up(service, bad_status):
    service.override.update(bad_status)
    client = VoiceClient(service.url)
    with pytest.raises(VoiceError):
        await client.open("voice-1")
    assert service.starts == service.stops == 1


async def test_reject_passthrough(service):
    service.passthrough = True
    with pytest.raises(VoiceError, match="直通"):
        await VoiceClient(service.url).open("voice-1")
    assert service.starts == 0


@pytest.mark.parametrize(
    "frame",
    [
        "error",
        "disconnect",
        bytes(20),
        struct.pack("<IIQQ", 0, 0, 0, 0),
        struct.pack("<IIQQ", 0, 2, 2, 0) + bytes(2),
        struct.pack("<IIQQ", 0, 2, 2, 0) + bytes(6),
        struct.pack("<IIQQ", 1, 2, 2, 0) + bytes(4),
        struct.pack("<IIQQ", 0, 2, 8, 0) + bytes(4),
        struct.pack("<IIQQ", 0, 2, 2, 9) + bytes(4),
    ],
)
async def test_reject_bad_frame_or_disconnect(service, frame):
    service.frame = frame
    client = VoiceClient(service.url)
    await client.open("voice-1")
    with pytest.raises(VoiceError, match="PCM16"):
        await client.send(b"\x01")
    await client.send(bytes(4))
    with pytest.raises(VoiceError) as error:
        await asyncio.wait_for(client.receive(), 2)
    assert "private" not in str(error.value)
    await client.close()


async def test_cancel_start_releases_server(service):
    service.hold_start.clear()
    client = VoiceClient(service.url)
    starting = asyncio.create_task(client.open("voice-1"))
    await asyncio.wait_for(service.starting.wait(), 2)
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    service.hold_start.set()
    assert service.stops == 1
    await client.open("voice-1")
    await client.close()
    assert service.peak == 1


async def test_bounded_audio_write_unblocks_on_close(service):
    service.frame = "hold"
    client = VoiceClient(service.url)
    await client.open("voice-1")
    sending = asyncio.create_task(client.send(bytes(4800)))
    async with asyncio.timeout(2):
        while not service.pcm:
            await asyncio.sleep(0.005)
    assert len(service.pcm) == 480
    await client.close()
    with pytest.raises(VoiceError):
        await sending


async def test_do_not_stop_replacement_session_after_disconnect(service):
    service.frame = "disconnect"
    client = VoiceClient(service.url)
    await client.open("voice-1")
    await client.send(bytes(4))
    with pytest.raises(VoiceError, match="断开"):
        await client.receive()
    service.status["ws"] = {"session": 2}
    await client.close()
    assert service.stops == 0


async def test_server_drop_counter_and_pcm_exclude_header(service):
    client = VoiceClient(service.url)
    await client.open("voice-1")
    service.frame = struct.pack("<IIQQ", 0, 2, 4, 2) + b"\x01\x00\x02\x00"
    await client.send(bytes(8))
    assert await client.receive() == (b"\x01\x00\x02\x00", 24000)
    assert client.input_end == 4
    assert client.dropped_samples == 2
    await client.close()


async def test_invalid_model_id_never_reaches_select(service):
    service.models = [{"id": "../start", "name": "无效音色"}]
    with pytest.raises(VoiceError, match="格式"):
        await VoiceClient(service.url).open("../start")
    assert service.sessions == service.starts == 0
