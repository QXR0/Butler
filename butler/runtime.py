"""One asyncio loop owns devices, the Live session and the optional voice connection."""

import asyncio
import itertools
from collections.abc import Callable
from contextlib import suppress

from .live import LiveCall, LiveError, list_devices
from .metrics import CallMetrics
from .playback import Playback
from .rvc import VoiceClient, VoiceError
from .settings import Settings


class Runtime:
    def __init__(self, emit: Callable):
        self.emit = emit
        self._ids = itertools.count(1)
        self._settings = Settings()
        self._devices = ([], [])
        self._call: LiveCall | None = None
        self._session: asyncio.Task | None = None
        self._discovery: asyncio.Task | None = None
        self._ending = False
        self._guides_enabled = True
        self._playback = self._new_playback()

    def _new_playback(self) -> Playback:
        return Playback(
            next(self._ids),
            lambda: VoiceClient(self._settings.voice_url),
            lambda *args: self.emit("voice", *args),
        )

    async def refresh(self) -> None:
        if self._session:
            return
        if self._discovery:
            self._discovery.cancel()
        settings = Settings.load()
        if settings.voice_url != self._settings.voice_url:
            await self._playback.close()
            self._playback = self._new_playback()
            self.emit("voice", "original")
        self._settings = settings
        self.emit("call", "idle")
        self.emit("key_available", bool(settings.api_key))
        # An absent VCClient can take seconds to refuse a TCP connection on Windows.
        # It must never delay a call, a mute action or a hangup.
        self._discovery = asyncio.create_task(self._find_models(settings.voice_url))
        try:
            self._devices = await asyncio.to_thread(list_devices)
            self.emit("devices", *self._devices)
        except Exception:
            self._devices = ([], [])
            self.emit("devices", [], [], "无法列出音频设备，请检查 Windows 声音设置并刷新。")

    async def _find_models(self, url: str) -> None:
        try:
            models = await VoiceClient(url).list_models()
            self.emit("models", models)
        except VoiceError as exc:
            self.emit("models", [], str(exc))
        except Exception:
            self.emit("models", [], "未能获取本机音色，请检查 VCClient v3。")

    async def voice(self, model_id: str) -> None:
        if not self._ending:
            await self._playback.select(model_id)

    async def guides(self, enabled: bool) -> None:
        self._guides_enabled = enabled
        if self._call:
            self._call.screen.guidance.enabled = enabled
            if not enabled:
                await self.clear_guide()

    async def clear_guide(self) -> None:
        if self._call:
            self._call.screen.guidance.clear()

    async def windows(self) -> None:
        if self._call and not self._ending:
            self._call.screen.pick()

    async def dismiss_picker(self) -> None:
        if self._call:
            self._call.screen.dismiss_picker()

    async def share(self, token: str) -> None:
        if self._call and not self._ending:
            self._call.screen.share(token)

    async def start(self, input_id: int, output_id: int) -> None:
        if self._session or self._ending:
            return
        if not self._settings.api_key:
            self.emit("call", "error", "请在 .env 中填写 GOOGLE_API_KEY 并刷新。")
            return
        inputs, outputs = self._devices
        if input_id not in dict(inputs) or output_id not in dict(outputs):
            self.emit("call", "error", "请刷新并重新选择麦克风和播放设备。")
            return
        if self._playback.state not in ("original", "active"):
            self.emit("call", "error", "请等待变声连接就绪，或切回原声。")
            return
        self._playback.metrics = CallMetrics(self._playback.metrics.call_id)
        self.emit("call", "connecting")
        self._session = asyncio.create_task(self._run(input_id, output_id, self._playback))

    async def _run(self, input_id: int, output_id: int, playback: Playback) -> None:
        def connected() -> None:
            if playback is self._playback and not self._ending:
                playback.metrics.connected()
                self.emit("call", "connected")

        def reconnecting(message: str) -> None:
            if playback is self._playback and not self._ending:
                playback.metrics.reconnects += 1
                self.emit("call", "reconnecting", message)

        reason = ""
        try:
            if self._ending:
                return
            self._call = LiveCall(
                api_key=self._settings.api_key,
                model=self._settings.model,
                gemini_voice=self._settings.gemini_voice,
                input_id=input_id,
                output_id=output_id,
                processor=playback,
                on_connected=connected,
                on_status=reconnecting,
                on_screen=self.emit,
            )
            self.emit("playout", self._call.playout)
            self._call.screen.guidance.enabled = self._guides_enabled
            await self._call.run()
            if not self._ending:
                reason = "通话已断开，请检查网络并重试。"
        except LiveError as exc:
            reason = str(exc)
        except Exception:
            reason = "无法完成通话，请检查音频设备与网络后重试。"
        finally:
            if self._ending:
                reason = ""
            self._ending = True
            self._call = None
            await playback.close()
            await asyncio.to_thread(playback.metrics.save, bool(reason))
            self._playback = self._new_playback()
            self._session = None
            self._ending = False
            self.emit("voice", "original")
            self.emit("call", "error" if reason else "idle", reason)

    async def mute(self, muted: bool) -> None:
        if self._call and not self._ending:
            self._call.set_muted(muted)
            self.emit("muted", muted)

    async def hangup(self) -> None:
        session = self._session
        if not session:
            await self._playback.close()
            self._playback = self._new_playback()
            self.emit("voice", "original")
            self.emit("call", "idle")
            return
        if not self._ending:
            self._ending = True
            self.emit("call", "ending")
            if self._call:
                # Close the mic gate and revoke all tool IDs before yielding.
                await self._call.stop()
                with suppress(Exception):
                    async with asyncio.timeout(6):
                        await self._playback.close()
        with suppress(asyncio.CancelledError, TimeoutError):
            await asyncio.wait_for(session, timeout=5)

    async def shutdown(self) -> None:
        await self.hangup()
        if self._discovery:
            self._discovery.cancel()
            await asyncio.gather(self._discovery, return_exceptions=True)
