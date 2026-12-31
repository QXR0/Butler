import asyncio
import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace


class FakePortAudio:
    def __init__(self):
        self.opened, self.writes = [], []
        self.written = asyncio.Event()
        self.terminated = self.disconnected = self.fail_open = False

    def open(self, **kwargs):
        self.opened.append(kwargs)
        if self.fail_open:
            raise OSError("device missing")
        if "input" in kwargs:
            self.callback = kwargs["stream_callback"]
        loop = asyncio.get_running_loop()

        def write(data):
            self.writes.append(data)
            loop.call_soon_threadsafe(self.written.set)

        return SimpleNamespace(
            start_stream=lambda: None,
            get_input_latency=lambda: 0.02,
            stop_stream=lambda: None,
            is_active=lambda: not self.disconnected,
            write=write,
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
        self.handshake = asyncio.Event()
        self.hold_setup = False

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
            self.handshake.set()
            if not self.hold_setup:
                self.received.put_nowait({"setupComplete": {"sessionId": "mock"}})
        else:
            self.sent.put_nowait(msg)

    async def close(self):
        pass

    def tool(self, name, call_id, **arguments):
        fn = {"name": name, "id": call_id, "args": arguments}
        self.received.put_nowait({"toolCall": {"functionCalls": [fn]}})

    def cancel_tools(self, *ids):
        self.received.put_nowait({"toolCallCancellation": {"ids": list(ids)}})

    async def result(self, call_id):
        message = await asyncio.wait_for(self.sent.get(), 7)
        (response,) = message["tool_response"]["functionResponses"]
        assert response["id"] == call_id
        return response["response"]

    def output(self, data, **extra):
        blob = {"data": base64.b64encode(data).decode(), "mimeType": "audio/pcm;rate=24000"}
        self.received.put_nowait(
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": blob}]}, **extra}}
        )
