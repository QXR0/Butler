"""Route only Gemini's PCM. Each call owns a fresh processor and each reset a fresh WS."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic

from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    OutputAudioRawFrame,
    StartFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from .metrics import CallMetrics
from .rvc import VoiceClient, VoiceError

RATE = 24_000
BLOCK_BYTES = RATE * 2 * 40 // 1000
MAX_BLOCKS = 50  # Bound queued model audio to two seconds, even for large SDK frames.


@dataclass
class Reply:
    turn: int
    first_pcm: float | None = None
    measured: bool = False


@dataclass
class Block:
    reply: Reply
    pcm: bytes | None  # None marks a natural turn end.


class Playback(FrameProcessor):
    def __init__(
        self,
        call_id: int,
        client_factory: Callable[[], VoiceClient],
        notify: Callable[[str, str, str], None],
    ):
        # Process Gemini frames in arrival order. No network I/O on this path.
        super().__init__(enable_direct_mode=True)
        self.metrics = CallMetrics(call_id)
        self._client_factory = client_factory
        self._notify = notify
        self._stream_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._stream: asyncio.Task | None = None
        self._queue: asyncio.Queue[Block] = asyncio.Queue(MAX_BLOCKS)
        self._started = False
        self._closed = False
        self._epoch = 0
        self._last_turn = 0
        self._reply: Reply | None = None
        self.model_id = ""
        self.state = "original"

    def _status(self, state: str, message: str = "") -> None:
        self.state = state
        self._notify(state, self.model_id, message)

    def _invalidate(self) -> None:
        self._epoch += 1
        self._reply = None
        self._queue = asyncio.Queue(MAX_BLOCKS)
        if self._stream:
            self._stream.cancel()
            self._stream = None

    async def select(self, model_id: str) -> None:
        if self._closed:
            return
        self._invalidate()
        self.model_id = model_id
        self._status("connecting" if model_id else "original")
        if model_id:
            self._open_stream()
        if self._started:
            await self.push_frame(InterruptionFrame())

    def _open_stream(self) -> None:
        task = asyncio.create_task(self._serve(self._epoch, self.model_id, self._queue))
        self._stream = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._invalidate()
            if self._started:
                await self.push_frame(InterruptionFrame())
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _serve(self, epoch: int, model: str, queue: asyncio.Queue[Block]) -> None:
        # The server only permits a single audio connection, even during a reset.
        async with self._stream_lock:
            client = None
            try:
                client = self._client_factory()
                await client.open(model, RATE)
                if self._epoch != epoch:
                    return
                self._status("active")
                await self._pump(client, epoch, queue)
            except Exception as exc:
                if epoch != self._epoch:
                    return
                # Cut playback immediately, even if REST cleanup takes a timeout.
                self._stream = None
                self._invalidate()
                self.metrics.voice_failures += 1
                message = (
                    str(exc) if isinstance(exc, VoiceError) else "变声服务中断，请重试或切回原声。"
                )
                self._status("error", message)
                if self._started:
                    await self.push_frame(InterruptionFrame())
            finally:
                if client is not None:
                    self.metrics.server_dropped_samples += client.dropped_samples
                    with suppress(VoiceError, OSError):
                        await client.close()

    async def _pump(self, client: VoiceClient, epoch: int, queue: asyncio.Queue[Block]) -> None:
        playing: Reply | None = None
        delivered = asyncio.Event()
        played_end = 0

        async def receive() -> None:
            nonlocal played_end
            while True:
                pcm, rate = await client.receive()
                if epoch != self._epoch:
                    return
                if playing is None or client.input_end <= played_end:
                    self.metrics.discarded_frames += 1
                    continue
                frame = TTSAudioRawFrame(audio=pcm, sample_rate=rate, num_channels=1)
                await self._play(playing, frame, "rvc")
                played_end = client.input_end
                delivered.set()

        async def finish() -> None:
            if playing is None:
                return
            await client.flush()
            async with asyncio.timeout(4):
                while played_end < client.sent_samples:
                    delivered.clear()
                    await delivered.wait()
            if self._epoch == epoch:
                await self.push_frame(TTSStoppedFrame())

        async def send() -> None:
            nonlocal playing
            while True:
                block = await queue.get()
                if playing is not None and (block.reply != playing or block.pcm is None):
                    await finish()
                    playing = None
                if self._epoch != epoch:
                    return
                if block.pcm is not None:
                    playing = block.reply
                    await client.send(block.pcm)

        tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _enqueue(self, block: Block) -> None:
        if self._queue.full():
            self._queue.get_nowait()
            self.metrics.queue_drops += 1
        self._queue.put_nowait(block)

    async def _play(self, reply: Reply, frame: TTSAudioRawFrame, route: str) -> None:
        frame.metadata.update(call_id=self.metrics.call_id, live_turn=reply.turn)
        if not reply.measured and reply.first_pcm is not None:
            reply.measured = True
            ms = round((monotonic() - reply.first_pcm) * 1000)
            self.metrics.first_output_ms[route].append(ms)
        await self.push_frame(frame)

    async def _audio(self, frame: TTSAudioRawFrame) -> None:
        reply = self._reply
        if (
            not reply
            or self.state == "error"
            or frame.metadata.get("live_turn") != reply.turn
            or frame.sample_rate != RATE
            or frame.num_channels != 1
            or not frame.audio
            or len(frame.audio) % 2
        ):
            self.metrics.discarded_frames += 1
            return
        if reply.first_pcm is None:
            reply.first_pcm = monotonic()
        if not self.model_id:
            await self._play(reply, frame, "original")
        else:
            for pos in range(0, len(frame.audio), BLOCK_BYTES):
                self._enqueue(Block(reply, frame.audio[pos : pos + BLOCK_BYTES]))

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if direction == FrameDirection.UPSTREAM:
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, StartFrame):
            self._started = True
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self._started = False
            self._closed = True
            self._invalidate()
        elif self._closed or isinstance(frame, InputAudioRawFrame):
            return
        elif isinstance(frame, InterruptionFrame):
            self.metrics.interruptions += 1
            self._invalidate()
            if self.model_id and self.state != "error":
                self._status("connecting")
                self._open_stream()
        elif isinstance(frame, LLMFullResponseStartFrame):
            turn = frame.metadata.get("live_turn")
            if not isinstance(turn, int) or turn <= self._last_turn:
                return
            self._last_turn = turn
            self._reply = Reply(turn)
        elif isinstance(frame, TTSAudioRawFrame):
            await self._audio(frame)
            return
        elif isinstance(frame, OutputAudioRawFrame):
            return
        elif isinstance(frame, (TTSStoppedFrame, LLMFullResponseEndFrame)):
            if frame.metadata.get("live_turn", self._last_turn) != self._last_turn:
                return
            reply, self._reply = self._reply, None
            if self.model_id:
                if reply and reply.first_pcm is not None and self.state != "error":
                    self._enqueue(Block(reply, None))
                if isinstance(frame, TTSStoppedFrame):
                    return
        await self.push_frame(frame, direction)
