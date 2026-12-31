"""Opt-in native smoke test: python -m tests.manual_guide.

Only the child card is inspected. No key, click or cursor movement is sent.
"""

import asyncio
import ctypes as c
import os
import subprocess
import sys
import threading
from ctypes import wintypes as w
from io import BytesIO

from PIL import Image
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from butler import windows
from butler.guide import GuideOverlay
from butler.screen_worker import observe

_user = c.WinDLL("user32")
_user.GetWindowRect.argtypes = (w.HWND, c.POINTER(w.RECT))
_user.GetForegroundWindow.restype = w.HWND
_user.GetWindowLongW.argtypes = (w.HWND, c.c_int)
_user.NotifyWinEvent.argtypes = (w.DWORD, w.HWND, w.LONG, w.LONG)


def _card():
    app = QApplication([])
    card = QWidget()
    card.setWindowTitle("Butler Guide")
    card.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    card.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    card.setGeometry(32, 48, 420, 212)
    button = QPushButton("Export", card)
    button.setGeometry(112, 76, 160, 60)
    button.setStyleSheet("background: #c8dafa; color: #042553; border: 2px solid blue")
    card.show()
    hwnd = int(card.winId())
    control = int(button.winId())

    class Commands(QObject):
        command = Signal(str)

        def listen(self):
            for line in sys.stdin:
                self.command.emit(line.strip())

        def apply(self, command):
            if command == "move":
                card.move(74, 80)
            if command == "scroll":
                _user.NotifyWinEvent(0x8015, hwnd, -4, 0)
            if command == "resize":
                card.resize(460, 212)
            QTimer.singleShot(125, lambda: print("ok", flush=True))

    actions = Commands()
    actions.command.connect(actions.apply, Qt.ConnectionType.QueuedConnection)
    threading.Thread(target=actions.listen, daemon=True).start()
    QTimer.singleShot(350, lambda: print(hwnd, control, flush=True))
    QTimer.singleShot(30000, app.quit)
    app.exec()


def _rect(hwnd):
    rect = w.RECT()
    assert _user.GetWindowRect(hwnd, c.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _error(mark, control):
    # Measure the actual painted raster of our widget relative to a native child.
    image = mark.grab().toImage()
    points = [
        (x, y)
        for x in range(image.width())
        for y in range(image.height())
        if image.pixelColor(x, y).alpha() > 200
    ]
    x0, y0, *_ = _rect(int(mark.winId()))
    xs, ys = zip(*points, strict=True)
    x1, y1, x2, y2 = _rect(control)
    return max(
        abs(x0 + (min(xs) + max(xs) + 1 - x1 - x2) / 2),
        abs(y0 + (min(ys) + max(ys) + 1 - y1 - y2) / 2),
    )


async def _pump(app):
    while True:
        app.processEvents()
        await asyncio.sleep(0.007)


async def _test(app):
    env = {**os.environ, "__PYVENV_LAUNCHER__": sys.executable}
    env.pop("GOOGLE_API_KEY", None)
    env.pop("GEMINI_API_KEY", None)
    child = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-m",
        "tests.manual_guide",
        "--card",
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    layer = GuideOverlay()
    points = []
    layer.target_changed.connect(points.append)
    pump = asyncio.create_task(_pump(app))

    async def command(name):
        child.stdin.write((name + "\n").encode())
        await child.stdin.drain()
        assert (await asyncio.wait_for(child.stdout.readline(), 3)).strip() == b"ok"
        await asyncio.sleep(0.1)

    try:
        hwnd, control = map(int, (await asyncio.wait_for(child.stdout.readline(), 8)).split())
        pid, tid, born, exe = windows._identity(hwnd)
        assert pid == child.pid
        window = windows.Window(hwnd, pid, exe, "Butler Guide", tid, born)
        frame = windows.frame_bounds(window)
        target = _rect(control)
        original = await asyncio.wait_for(observe(window, "look_at_screen"), 6)
        assert isinstance(original, bytes)
        focus = _user.GetForegroundWindow()
        assert layer.show_target(window, frame, target, "highlight")
        await asyncio.sleep(0.12)
        (mark,) = layer._marks.values()
        assert _user.GetForegroundWindow() == focus
        flags = _user.GetWindowLongW(int(mark.winId()), -20)
        assert flags & 0x80020 == 0x80020  # layered + input transparent
        assert windows._user.WindowFromPhysicalPoint(w.POINT(*points[-1])) == control
        errors = [_error(mark, control)]
        marked = await asyncio.wait_for(observe(window, "look_at_screen"), 5)
        assert points[-1] is not None
        with Image.open(BytesIO(original)) as first, Image.open(BytesIO(marked)) as second:
            assert first.size == second.size and first.tobytes() == second.tobytes()
        print("focus retained, transparent native hit test, WGC pixels unchanged")
        await command("move")
        assert points[-1] is not None and len(points) >= 2
        errors.append(_error(mark, control))
        print("centre error before/after move (physical px):", errors)
        assert max(errors) <= 2
        await command("scroll")
        assert points[-1] is None
        frame, target = windows.frame_bounds(window), _rect(control)
        assert layer.show_target(window, frame, target, "arrow")
        await command("resize")
        assert points[-1] is None
        assert layer.show_target(window, windows.frame_bounds(window), target, "circle")
        cover = QWidget()
        cover.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        cover.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        cover.setGeometry(174, 146, 184, 90)
        cover.show()
        await asyncio.sleep(0.2)
        assert points[-1] is None
        cover.close()
        print("scroll notification, resize, occlusion cleared guide and gaze")
    finally:
        layer.clear()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        if child.returncode is None:
            child.terminate()
        await child.wait()


if __name__ == "__main__":
    os.environ["QT_QPA_PLATFORM"] = "windows"
    if "--card" in sys.argv:
        _card()
    else:
        asyncio.run(_test(QApplication([])))
