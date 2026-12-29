"""Wire tests against a local server implementing the VCClient v3 API v1 subset."""

import asyncio
import struct

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

_HEADER = "u32 seq, u32 n_samples, u64 input_end, u64 dropped (little endian, 24 bytes), then PCM"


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
        self.has_pcm = asyncio.Event()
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
                self.has_pcm.set()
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
