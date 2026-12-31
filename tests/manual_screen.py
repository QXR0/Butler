"""Opt-in Windows smoke test. Only read the three synthetic HWNDs created here.

Run separately with python -m pytest -s tests/manual_screen.py. The default
suite does not collect this module or start native desktop capture.
"""

import asyncio
import base64
import io
import json
import os
import sys
import time
from contextlib import asynccontextmanager

from PIL import Image

from butler import windows
from tests.test_runtime import app as app
from tests.test_screen import authorize

TITLE = "Butler · Synthetic card"


def show_cards():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget

    qt = QApplication([])
    widgets = []
    for color in ("#da1305", "#0a1bd2", "#008800"):
        widget = QWidget()
        widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        widget.setWindowTitle(TITLE)
        box = QVBoxLayout(widget)
        text = QPlainTextEdit("Butler test\nsecond line")
        text.setStyleSheet(f"color: white; background-color: {color}")
        box.addWidget(text)
        if len(widgets) == 2:
            password = QLineEdit("dummy")
            password.setEchoMode(QLineEdit.EchoMode.Password)
            box.addWidget(password)
        widget.setGeometry(32, 48, 220, 135)
        widget.show()
        widgets.append(widget)
    handles = [int(widget.winId()) for widget in widgets]
    QTimer.singleShot(300, lambda: print(json.dumps(handles), flush=True))
    QTimer.singleShot(30000, qt.quit)
    qt.exec()


@asynccontextmanager
async def synthetic_windows():
    process = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-m",
        "tests.manual_screen",
        env={**os.environ, "__PYVENV_LAUNCHER__": sys.executable, "QT_QPA_PLATFORM": "windows"},
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        handles = json.loads(await asyncio.wait_for(process.stdout.readline(), 10))
        targets = []
        for hwnd in handles:
            pid, tid, born, exe = windows._identity(hwnd)
            assert pid == process.pid
            targets.append(windows.Window(hwnd, pid, exe, TITLE, tid, born))
        yield targets
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()


async def pump_audio(app):
    while app.runtime._call:
        app.audio.callback(bytes(640), 320, None, 0)
        await asyncio.sleep(0.02)


async def test_overlapping_windows_and_protected_input(app, monkeypatch):
    async with synthetic_windows() as targets:
        monkeypatch.setattr(windows, "list_windows", lambda: targets)
        await app.runtime.start(0, 1)
        await app.expect("call", "connected")
        send = app.wire.send
        audio_count = 0

        async def count_audio(data):
            nonlocal audio_count
            if "audio" in json.loads(data).get("realtime_input", {}):
                audio_count += 1
            else:
                await send(data)

        app.wire.send = count_audio
        audio_task = asyncio.create_task(pump_audio(app))
        try:
            for index in range(3):
                await authorize(app, index)
                app.wire.tool("read_page", f"page-{index}")
                page = await app.wire.result(f"page-{index}")
                if index == 2:
                    assert page == {"status": "sensitive"}
                    app.wire.tool("look_at_screen", "blocked")
                    assert await app.wire.result("blocked") == {"status": "unsafe_or_unavailable"}
                    break
                assert page["status"] == "ok" and "second line" in page["text"]
                before = audio_count
                start = time.monotonic()
                app.wire.tool("look_at_screen", f"image-{index}")
                msg = await asyncio.wait_for(app.wire.sent.get(), 7)
                elapsed = time.monotonic() - start
                data = msg["realtime_input"]["video"]["data"]
                with Image.open(io.BytesIO(base64.urlsafe_b64decode(data))) as image:
                    color = image.getpixel((image.width // 2, image.height // 2))
                    assert color[index * 2] > 170 and color[1] < 60
                assert (await app.wire.result(f"image-{index}"))["status"] == "transport_sent"
                assert audio_count > before
                print(f"Card {index + 1}: {elapsed:.3f} s to simulated WebSocket")
                await asyncio.sleep(1.05)
        finally:
            audio_task.cancel()
            await asyncio.gather(audio_task, return_exceptions=True)
    await app.expect("shared", "")
    await app.runtime.hangup()


if __name__ == "__main__":
    show_cards()
