"""Windows entry point. Qt stays on the main thread and never waits on an API call."""

import argparse
import asyncio
import logging
import threading
from functools import partial

from loguru import logger
from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication

from .ui import MainWindow


class Desktop(QObject):
    changed = Signal(str, tuple)

    def __init__(self, window: MainWindow):
        super().__init__()
        self.window = window
        self.changed.connect(self._render, Qt.ConnectionType.QueuedConnection)
        self._ready = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._worker()), name="calls")
        self._thread.start()
        self._ready.wait()
        for name in (
            "refresh",
            "start",
            "mute",
            "hangup",
            "voice",
            "windows",
            "dismiss_picker",
            "share",
        ):
            getattr(window, name + "_requested").connect(partial(self.request, name))

    def request(self, name: str, *args) -> None:
        if not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._queue.put_nowait, (name, args))

    def shutdown(self) -> None:
        if self._thread.is_alive():
            self.request("quit")
        self._thread.join()

    @Slot(str, tuple)
    def _render(self, name: str, args: tuple) -> None:
        getattr(self.window, "set_" + name)(*args)

    async def _worker(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._ready.set()
        try:
            from .runtime import Runtime

            runtime = Runtime(lambda name, *args: self.changed.emit(name, args))
            try:
                await runtime.refresh()
                while True:
                    name, args = await self._queue.get()
                    if name == "quit":
                        break
                    await getattr(runtime, name)(*args)
            finally:
                await runtime.shutdown()
        except Exception:
            self.changed.emit("devices", ([], [], "启动或运行异常，请检查依赖后重启。"))
            self.changed.emit("call", ("error",))


async def check() -> None:
    from .live import list_devices
    from .rvc import VoiceClient, VoiceError
    from .settings import Settings

    settings = Settings.load()
    print("GOOGLE_API_KEY", "已配置，未请求 Gemini" if settings.api_key else "未配置")
    try:
        inputs, outputs = await asyncio.to_thread(list_devices)
        print(f"输入设备 {len(inputs)} 个，输出设备 {len(outputs)} 个（含不同驱动）")
    except Exception:
        print("无法列出设备，请检查 Windows 音频服务。")
    try:
        models = await VoiceClient(settings.voice_url).list_models()
        print(f"本机 VCClient 已注册 {len(models)} 个音色")
    except VoiceError as exc:
        print(f"可选变声服务不可用。{exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Butler 中文语音通话")
    parser.add_argument("--check", action="store_true", help="仅检查配置、设备列表和本机音色")
    args = parser.parse_args()
    # Framework debug messages can contain transcripts, URLs or resumption tokens.
    logger.remove()
    logging.disable(logging.CRITICAL)
    if args.check:
        asyncio.run(check())
        return 0
    app = QApplication([])
    app.setApplicationName("Butler")
    window = MainWindow()
    desktop = Desktop(window)
    window.show()
    try:
        return app.exec()
    finally:
        desktop.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
