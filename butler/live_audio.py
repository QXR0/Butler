"""Pipecat local transports with capture-time mute and ordered playback."""

import asyncio
import time
from contextlib import suppress

import pyaudio
from pipecat.frames.frames import InputAudioRawFrame, InterruptionFrame, OutputAudioRawFrame
from pipecat.transports.local.audio import LocalAudioInputTransport, LocalAudioOutputTransport

from .animation import Playout

DEVICE_ERROR = "音频设备不可用。请检查麦克风权限、耳机连接，刷新后选择支持的设备（建议 MME）。"


def list_devices() -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Enumerate PortAudio devices without opening any streams."""
    audio = pyaudio.PyAudio()
    try:
        inputs, outputs = [], []
        for index in range(audio.get_device_count()):
            info = audio.get_device_info_by_index(index)
            host = audio.get_host_api_info_by_index(info["hostApi"])["name"]
            name = info["name"]
            if isinstance(name, bytes):
                name = name.decode("utf-8", errors="replace")
            device = (index, f"{name} · {host} #{index}")
            if info["maxInputChannels"]:
                inputs.append(device)
            if info["maxOutputChannels"]:
                outputs.append(device)
        for devices, default in (
            (inputs, audio.get_default_input_device_info),
            (outputs, audio.get_default_output_device_info),
        ):
            with suppress(OSError):
                selected = default()["index"]
                devices.sort(key=lambda item: item[0] != selected)
        return inputs, outputs
    finally:
        audio.terminate()


class CaptureGate:
    """Swap a single immutable snapshot across the PortAudio and asyncio threads."""

    def __init__(self):
        self._snapshot = None
        self.latency = 0.020

    def enable(self, enabled: bool):
        # Drop any device-buffered audio straddling the unmute boundary.
        self._snapshot = (object(), time.monotonic() + self.latency) if enabled else None

    def capture(self, data: bytes, rate: int) -> InputAudioRawFrame | None:
        snapshot = self._snapshot
        now = time.monotonic()
        if snapshot is None or now < snapshot[1]:
            return None
        frame = InputAudioRawFrame(audio=data, sample_rate=rate, num_channels=1)
        frame.metadata.update(capture_id=snapshot[0], captured=now)
        return frame

    def accepts(self, frame: InputAudioRawFrame) -> bool:
        snapshot = self._snapshot
        return (
            snapshot is not None
            and frame.metadata.get("capture_id") is snapshot[0]
            and time.monotonic() - frame.metadata["captured"] < 0.25
        )


class Microphone(LocalAudioInputTransport):
    def __init__(self, audio, params, gate: CaptureGate, stopped: asyncio.Event):
        super().__init__(audio, params)
        self.gate = gate
        self.stopped = stopped
        self.last_callback = None

    async def setup(self, setup):
        if not self.stopped.is_set():
            await super().setup(setup)
            self.gate.latency = max(0.020, self._in_stream.get_input_latency())
            self.last_callback = time.monotonic()

    def _audio_in_callback(self, in_data, frame_count, time_info, status):
        self.last_callback = time.monotonic()
        frame = self.gate.capture(in_data, self.sample_rate)
        if frame is not None:
            asyncio.run_coroutine_threadsafe(self.push_audio_frame(frame), self.get_event_loop())
        return None, pyaudio.paContinue

    def active(self) -> bool:
        return bool(
            self._in_stream
            and self._in_stream.is_active()
            and (self.last_callback is None or time.monotonic() - self.last_callback < 3)
        )


class Speaker(LocalAudioOutputTransport):
    def __init__(self, audio, params, stopped: asyncio.Event, playout: Playout):
        super().__init__(audio, params)
        # In 1.19 the default input queue gives InterruptionFrame priority over
        # audio that it has not forwarded to the (flushable) playout queue yet.
        self._enable_direct_mode = True
        self.stopped = stopped
        self.playout = playout
        self._latency = 0.0

    async def setup(self, setup):
        await super().setup(setup)
        with suppress(AttributeError, OSError, ValueError):
            self._latency = self._out_stream.get_output_latency()

    async def write_frame(self, frame):
        if self.stopped.is_set():
            return False
        try:
            generation, started = self.playout.generation, time.monotonic()
            written = await super().write_frame(frame)
            if written and not self.stopped.is_set() and isinstance(frame, OutputAudioRawFrame):
                self.playout.written(
                    generation,
                    frame.audio,
                    frame.sample_rate,
                    started,
                    time.monotonic(),
                    self._latency,
                )
            return written
        except (OSError, ValueError) as error:
            self.playout.reset()
            await self.push_error(DEVICE_ERROR, exception=error, force_treat_as_permanent=True)
            return False

    async def process_frame(self, frame, direction):
        if isinstance(frame, InterruptionFrame):
            self.playout.reset()
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            # Discard the old rate converter's filter tail for converted audio.
            for sender in self._media_senders.values():
                sender._resampler = None

    def active(self) -> bool:
        return bool(self._out_stream and self._out_stream.is_active())
