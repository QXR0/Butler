"""Opt-in synthetic Windows UIA and WGC checks. No Gemini or user input."""

import asyncio
import os
import subprocess
import sys
from io import BytesIO

from PIL import Image

from butler import windows
from butler.screen_worker import observe
from butler.settings import ROOT
from butler.window_capture import ZOOM_SIZE, WindowImage

TITLE = "Butler synthetic frame"
LABEL = "导出"


def _show():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QCursor
    from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton, QWidget

    app = QApplication([])
    widget = QWidget()
    widget.setWindowTitle(TITLE)
    widget.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    widget.setStyleSheet("background: white")
    widget.resize(1040, 680)
    editor = QPlainTextEdit("Synthetic editor\nline 2849", widget)
    editor.setGeometry(370, 135, 300, 80)
    button = QPushButton(LABEL, widget)
    button.setGeometry(420, 290, 200, 100)
    button.setStyleSheet("background: #1460d8; color: white; border: none")
    cursor = QCursor.pos()
    area = (app.screenAt(cursor) or app.primaryScreen()).availableGeometry()
    position = cursor - widget.rect().center()
    position.setX(max(area.left(), min(position.x(), area.right() - widget.width() + 1)))
    position.setY(max(area.top(), min(position.y(), area.bottom() - widget.height() + 1)))
    widget.move(position)
    widget.show()
    QTimer.singleShot(
        350,
        lambda: print(
            int(widget.winId()),
            widget.width(),
            widget.height(),
            widget.devicePixelRatioF(),
            flush=True,
        ),
    )
    QTimer.singleShot(25000, app.quit)
    app.exec()


async def test_localize_and_capture():
    env = {**os.environ, "__PYVENV_LAUNCHER__": sys.executable, "QT_QPA_PLATFORM": "windows"}
    env.pop("GOOGLE_API_KEY", None)
    env.pop("GEMINI_API_KEY", None)
    child = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-m",
        "tests.manual_vision",
        cwd=ROOT,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        raw = await asyncio.wait_for(child.stdout.readline(), 8)
        handle, width, height, scale = raw.split()
        hwnd = int(handle)
        pid, tid, born, exe = windows._identity(hwnd)
        assert pid == child.pid
        target = windows.Window(hwnd, pid, exe, TITLE, tid, born)
        bounds = windows.frame_bounds(target)
        assert bounds
        x, y, right, bottom = bounds
        print(
            "Pointer currently inside synthetic window",
            windows.pointer_position(target) is not None,
        )
        times = {}
        control = await observe(target, "locate_control", LABEL, timings_ms=times)
        assert control["status"] == "ok", control["status"]
        x1, y1, x2, y2 = control["bounds"]
        delta = max(abs(x1 + x2 - x - right), abs(y1 + y2 - y - bottom)) / 2
        print("UIA center error (px)", delta, "timings (ms)", times)
        print(
            "Qt size and DPR",
            int(width),
            int(height),
            float(scale),
            "DWM size",
            right - x,
            bottom - y,
            "UIA relative rect",
            x1 - x,
            y1 - y,
            x2 - x,
            y2 - y,
        )
        assert delta <= 2
        page = await observe(target, "read_page")
        assert page["status"] == "ok" and "line 2849" in page["text"]
        print("Read multiline editor through UIA")
        for tool in ("zoom_pointer", "look_at_screen"):
            result = await observe(target, tool)
            assert isinstance(result, WindowImage), result
            print(tool, "timings (ms)", result.timings_ms)
            assert result.bounds == bounds
            assert result.full_size == (right - x, bottom - y)
            left, top, end, lower = result.crop
            if tool == "zoom_pointer":
                assert result.encoded_size == ZOOM_SIZE == (end - left, lower - top)
            else:
                assert result.crop == (0, 0, *result.full_size)
            with Image.open(BytesIO(result)) as image:
                assert image.size == result.encoded_size
                tx = ((3 * x1 + x2) / 4 - x - left) * image.width / (end - left)
                ty = ((y1 + y2) / 2 - y - top) * image.height / (lower - top)
                red, _, blue = image.getpixel((round(tx), round(ty)))
                assert red < 60 and blue > 170
            await asyncio.sleep(1.05)
    finally:
        if child.returncode is None:
            child.terminate()
        await child.wait()


if __name__ == "__main__":
    _show()
