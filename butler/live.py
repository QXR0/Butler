"""Single-use Windows speech-to-speech call on one asyncio event loop."""

import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import suppress

import pyaudio
from loguru import logger
from pipecat.frames.frames import (
    FunctionCallResultFrame,
    InputAudioRawFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.google.gemini_live.llm import (
    ContextWindowCompressionParams,
    GeminiLiveLLMService,
    GeminiModalities,
)
from pipecat.transports.local.audio import LocalAudioTransportParams
from pipecat.utils.types import NOT_GIVEN
from pipecat.workers.runner import WorkerRunner

from .animation import Playout
from .live_audio import DEVICE_ERROR, CaptureGate, Microphone, Speaker, list_devices
from .screen import INSTRUCTIONS, TOOLS, ScreenShare, declarations

__all__ = ["LiveCall", "LiveError", "list_devices"]

# Pipecat logs system prompts and session handles. Never expose provider errors
# verbatim, even at debug level.
logger.disable("pipecat")
for _library in ("google_genai", "websockets.client"):
    logging.getLogger(_library).setLevel(logging.CRITICAL)

NETWORK_ERROR = "无法连接 Gemini Live。请检查网络、代理和服务可用性后重试。"
CALL_ERROR = "通话异常结束。请检查音频设备和网络后重新接通。"
CONNECT_TIMEOUT = 20


class LiveError(RuntimeError):
    """Only fixed, user-facing descriptions may cross the UI boundary."""


def _connection_error(error: Exception | None) -> str:
    reason = str(error).lower()
    if any(t in reason for t in ("api key", "api_key", "401", "unauthenticated")):
        return "Gemini 鉴权失败。请检查 GOOGLE_API_KEY 是否正确且未过期。"
    if any(t in reason for t in ("429", "quota", "resource_exhausted", "rate limit")):
        return "Gemini Live 配额不足或请求太频繁。请核对配额后再试。"
    if "inactivity" in reason:
        return "Gemini Live 因长时间未收到语音已断开。请重新接通。"
    if any(t in reason for t in ("404", "model", "not_found", "bidi", "invalid_argument")):
        return "Gemini Live 模型或配置不可用。请检查模型名称和账号的实时语音权限。"
    if any(t in reason for t in ("403", "permission", "forbidden", "location")):
        return "Gemini 拒绝访问。请检查 GOOGLE_API_KEY、账号权限及服务可用地区。"
    return NETWORK_ERROR


class _Gemini(GeminiLiveLLMService):
    """Small adapter for the connection and frame hooks in Pipecat 1.19."""

    def __init__(self, call: "LiveCall"):
        super().__init__(
            api_key=call.api_key,
            start_video_paused=True,
            tools=declarations(call.model),
            inference_on_context_initialization=False,
            settings=self.Settings(
                model=call.model,
                voice=call.gemini_voice or NOT_GIVEN,
                modalities=GeminiModalities.AUDIO,
                language="zh-Hans",
                system_instruction=(
                    "你正在和用户进行语音通话。默认用自然、简洁的普通话回答。"
                    "根据对话的情绪调整语气、节奏和停顿。被打断时先听用户说完。" + INSTRUCTIONS
                ),
                context_window_compression=ContextWindowCompressionParams(enabled=True),
            ),
        )
        self.call = call
        for name in TOOLS:
            self.register_function(name, call.screen.handle, cancel_on_interruption=True)
        # Explicitly refuse unadvertised calls without forwarding their arguments.
        self.register_function(None, call.screen.handle, cancel_on_interruption=True)
        self._turn = 0
        self._discard = False
        self._recovering = False

    async def _connect(self, session_resumption_handle=None):
        if not self.call.stopped.is_set():
            await super()._connect(session_resumption_handle)

    async def _connection_task_handler(self, config):
        # The SDK expects these fields directly on LiveConnectConfig.
        generation = config.generation_config
        config.response_modalities = generation.response_modalities
        config.speech_config = generation.speech_config
        config.max_output_tokens = generation.max_output_tokens
        config.generation_config = None
        # The service requests transcripts by default. This pipeline needs PCM only.
        config.input_audio_transcription = None
        config.output_audio_transcription = None
        if not self.call.stopped.is_set():
            await super()._connection_task_handler(config)

    async def _handle_session_ready(self, session):
        if self.call.stopped.is_set():
            return
        if session.setup_complete is None:
            self.call._fail("Gemini Live 未确认接通。请核对模型与 API 权限。")
            return
        if self._context is None:
            # Pipecat starts sending realtime audio only after context initialization.
            # No aggregator or stored messages are needed with server-side VAD.
            await self._handle_context(LLMContext())
        await super()._handle_session_ready(session)
        self._discard = False
        self.call._session_ready = self._ready_for_realtime_input
        if self.call._session_ready and not self.call.stopped.is_set():
            self.call.screen.connect(session)
        self.call._update_connection()

    async def _handle_connection_lost(self, error):
        if self.call.stopped.is_set() or self._recovering:
            return
        self._recovering = True
        try:
            self.call.screen.disconnect()
            self._ready_for_realtime_input = False
            self.call._session_ready = False
            self.call._update_connection()
            if self.call._started:
                await self.push_frame(InterruptionFrame())
            await super()._handle_connection_lost(error)
        finally:
            self._recovering = False

    async def _handle_connection_error(self, error):
        reason = _connection_error(error)
        if reason != NETWORK_ERROR or not self.call._ever_connected:
            self.call._fail(reason)
            return False
        # Pipecat caps consecutive connection failures at three and uses the
        # latest resumption handle when reconnecting the existing pipeline.
        if not await super()._handle_connection_error(error):
            self.call._fail(reason)
            return False
        self.call.on_status("网络中断，正在重新连接 Gemini Live…")
        await asyncio.sleep(0.5 * self._consecutive_failures)
        return not self.call.stopped.is_set()

    async def _handle_send_error(self, error):
        if not self._disconnecting and self._session:
            await self._handle_connection_lost(error)

    async def _send_user_audio(self, frame):
        if self.call._gate.accepts(frame):
            try:
                async with asyncio.timeout(3):
                    await super()._send_user_audio(frame)
            except TimeoutError:
                self.call._fail(NETWORK_ERROR)

    async def _handle_server_message(self, message):
        if self.call.stopped.is_set() or self._recovering:
            return
        if message.tool_call_cancellation:
            for call_id in message.tool_call_cancellation.ids or []:
                self.call.screen.cancel(call_id)
        if message.tool_call:
            message.tool_call.function_calls = [
                fn
                for fn in message.tool_call.function_calls or []
                if self.call.screen.reserve(fn.id)
            ]
        content = message.server_content
        if content and content.interrupted:
            self.call.screen.guidance.clear()
            self._discard = True
        if content and self._discard:
            # The interrupted turn ends with turn_complete. A trailing model
            # fragment (even on the interruption message itself) is obsolete.
            content.model_turn = None
        await super()._handle_server_message(message)
        if content and content.turn_complete:
            self.call.screen.guidance.evidence = None
            self._discard = False

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        if isinstance(frame, FunctionCallResultFrame):
            # Deliver through Pipecat's SDK adapter once. Keep shared text out
            # of both audio branches and reject results from expired calls.
            if direction == FrameDirection.DOWNSTREAM and self.call.screen.filter_result(frame):
                try:
                    if await self.call.screen.send_image(frame):
                        self._completed_tool_calls.add(frame.tool_call_id)
                        return
                except Exception as error:
                    # An ambiguous send must not be replayed on a new connection.
                    await self._handle_send_error(error)
                    return
                await self._handle_function_call_result(frame)
            return
        if isinstance(frame, InputAudioRawFrame):
            # Gemini already received it. Only model audio belongs downstream.
            return
        if isinstance(frame, LLMFullResponseStartFrame):
            self._turn += 1
        if isinstance(frame, TTSAudioRawFrame):
            # 1.19 appends every PCM chunk to an unused session-long bytearray.
            self._bot_audio_buffer.clear()
            if self.call.stopped.is_set() or self._discard:
                return
        if isinstance(
            frame,
            (LLMFullResponseStartFrame, TTSAudioRawFrame, TTSStoppedFrame, LLMFullResponseEndFrame),
        ):
            frame.metadata["live_turn"] = self._turn
        await super().push_frame(frame, direction)


class LiveCall:
    """Own the microphone, one Gemini Live session and one playback device."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        input_id: int,
        output_id: int,
        processor: FrameProcessor,
        on_connected: Callable[[], None],
        on_status: Callable[[str], None],
        gemini_voice: str = "",
        on_screen: Callable = lambda *_: None,
    ):
        self.api_key, self.model = api_key, model
        self.gemini_voice = gemini_voice.strip()
        self.input_id, self.output_id = input_id, output_id
        self.processor = processor
        self.on_connected, self.on_status = on_connected, on_status
        self.screen = ScreenShare(on_screen)
        self.playout = Playout()
        self.stopped = asyncio.Event()
        self._gate = CaptureGate()
        self._muted = False
        self._started = self._session_ready = self._connected = self._ever_connected = False
        self._error = None
        self._used = False

    def _update_connection(self):
        ready = self._started and self._session_ready and not self.stopped.is_set()
        if self._connected == ready:
            return
        self._connected = ready
        self._gate.enable(ready and not self._muted)
        if ready:
            self._ever_connected = True
            self.on_connected()
        else:
            self._deadline = time.monotonic() + CONNECT_TIMEOUT

    def set_muted(self, muted: bool):
        self._muted = muted
        self.screen.mute(muted)
        self._gate.enable(self._connected and not muted and not self.stopped.is_set())

    def _fail(self, message: str):
        if not self.stopped.is_set():
            self._error = message
            self._request_stop()

    def _request_stop(self):
        self.stopped.set()
        self.playout.reset()
        self.screen.disconnect()
        self._gate.enable(False)

    async def stop(self):
        self._request_stop()

    async def _watch(self, worker, microphone, speaker):
        while not self.stopped.is_set():
            self.screen.check_window()
            if not self._connected and time.monotonic() > self._deadline:
                self._fail(NETWORK_ERROR)
                break
            if self._started:
                try:
                    if not microphone.active() or not speaker.active():
                        self._fail(DEVICE_ERROR)
                        break
                except (OSError, ValueError):
                    self._fail(DEVICE_ERROR)
                    break
            with suppress(TimeoutError):
                await asyncio.wait_for(self.stopped.wait(), 0.5)
        await worker.cancel()

    async def _run_pipeline(self, audio, gemini):
        params = LocalAudioTransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
            audio_out_10ms_chunks=2,
            audio_out_end_silence_secs=0,
            write_timeout_secs=3,
            input_device_index=self.input_id,
            output_device_index=self.output_id,
        )
        microphone = Microphone(audio, params, self._gate, self.stopped)
        speaker = Speaker(audio, params, self.stopped, self.playout)
        worker = PipelineWorker(
            Pipeline([microphone, gemini, self.processor, speaker]),
            enable_rtvi=False,
            enable_turn_tracking=False,
            idle_timeout_secs=None,
            processor_unusable_policy=ProcessorUnusablePolicy.CANCEL,
        )

        @worker.event_handler("on_pipeline_started")
        async def started(worker, frame):
            self._started = True
            if microphone.active() and speaker.active():
                self._update_connection()
            else:
                self._fail(DEVICE_ERROR)

        @worker.event_handler("on_pipeline_error")
        async def failed(worker, frame):
            if frame.processor in (microphone, speaker):
                self._fail(DEVICE_ERROR)
            elif frame.processor is gemini:
                self._fail(_connection_error(frame.exception))
            else:
                self._fail(CALL_ERROR)

        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        self._deadline = time.monotonic() + CONNECT_TIMEOUT
        guard = asyncio.create_task(self._watch(worker, microphone, speaker))
        try:
            await runner.run()
        finally:
            guard.cancel()
            with suppress(asyncio.CancelledError):
                await guard

    async def run(self):
        if self._used or self.stopped.is_set():
            return
        self._used = True
        if not self.api_key.strip():
            raise LiveError("请先配置 GOOGLE_API_KEY，再开始通话。")
        if not self.model.strip():
            raise LiveError("请配置 Gemini Live 模型名称。")
        try:
            audio = pyaudio.PyAudio()
            try:
                gemini = _Gemini(self)
                try:
                    await self._run_pipeline(audio, gemini)
                finally:
                    self.screen.disconnect()
                    self._gate.enable(False)
                    with suppress(Exception):
                        await gemini._client.aio.aclose()
                    with suppress(Exception):
                        gemini._client.close()
            finally:
                audio.terminate()
        except OSError:
            self._fail(DEVICE_ERROR)
        except Exception:  # noqa: BLE001 - never expose raw SDK errors to the UI
            self._fail(CALL_ERROR)
        if not self.stopped.is_set():
            self._fail(CALL_ERROR)
        if self._error:
            raise LiveError(self._error) from None
