"""Opt-in Windows fixtures for Gemini Live. No user window enumeration or synthetic input."""

import asyncio
import os
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass

from butler import windows
from butler.settings import ROOT

TITLE = "Butler · 测试窗口"


def _show(kind, digits):
    from PySide6.QtCore import QObject, Qt, QTimer, Signal
    from PySide6.QtGui import QCursor, QFont, QPainter, QPen, QPixmap, QTextCursor
    from PySide6.QtWidgets import (
        QApplication,
        QLabel,
        QPlainTextEdit,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )

    app = QApplication([])
    widget = QWidget()
    widget.setWindowTitle(TITLE)
    widget.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, kind != "selection")
    widget.setStyleSheet("background: white; color: #132544; font: 24px 'Microsoft YaHei UI'")
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    if kind == "guide":
        layout.setContentsMargins(96, 72, 96, 72)
        button = QPushButton("导出")
        button.setFixedSize(176, 70)
        button.setStyleSheet("border: 3px solid #1760bf; background: #ebf5ff")
        layout.addWidget(button)
        widget.adjustSize()
        widget.move(app.primaryScreen().availableGeometry().center() - widget.rect().center())
    elif kind in ("pointer", "zoom"):
        if kind == "zoom":
            layout.setContentsMargins(380, 290, 380, 290)
        button = QPushButton(f"导出 {digits}")
        button.setFixedSize(250, 96)
        button.setStyleSheet("border: 3px solid #1760bf; background: #ebf5ff")
        layout.addWidget(button)
        widget.adjustSize()
        widget.move(QCursor.pos() - widget.rect().center())
    elif kind == "selection":
        left = f"{(int(digits) + 4231) % 10000:04d}   "
        right = f"   {(int(digits) + 8276) % 10000:04d}"
        edit = QPlainTextEdit(left + digits + right)
        edit.setReadOnly(True)
        edit.setFixedSize(380, 80)
        edit.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        layout.addWidget(edit)
    elif kind == "image":
        picture = QLabel()
        picture.setAccessibleName("蓝框数字卡")
        layout.addWidget(picture)

        class Updates(QObject):
            change = Signal(str)

            def listen(self):
                for line in sys.stdin:
                    self.change.emit(line.strip())

            def draw(self, number):
                pixmap = QPixmap(440, 192)
                pixmap.fill(Qt.GlobalColor.white)
                with QPainter(pixmap) as painter:
                    painter.setPen(QPen(Qt.GlobalColor.blue, 5))
                    painter.drawRect(pixmap.rect().adjusted(12, 12, -12, -12))
                    painter.setFont(QFont("Consolas", 76, QFont.Weight.Bold))
                    painter.setPen(Qt.GlobalColor.black)
                    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, number)
                picture.setPixmap(pixmap)
                if widget.isVisible():
                    QTimer.singleShot(100, lambda: print("changed", flush=True))

        updates = Updates()
        updates.draw(digits)
        updates.change.connect(updates.draw, Qt.ConnectionType.QueuedConnection)
        threading.Thread(target=updates.listen, daemon=True).start()
    else:
        raise ValueError("Unexpected synthetic window type")
    widget.show()
    if kind == "selection":
        widget.activateWindow()
        edit.setFocus()
        cursor = edit.textCursor()
        cursor.setPosition(len(left))
        cursor.setPosition(len(left + digits), QTextCursor.MoveMode.KeepAnchor)
        edit.setTextCursor(cursor)
    QTimer.singleShot(350, lambda: print(int(widget.winId()), flush=True))
    QTimer.singleShot(60000, app.quit)
    app.exec()


@dataclass
class Card:
    window: windows.Window
    child: asyncio.subprocess.Process

    async def change(self, digits):
        assert len(digits) == 4 and digits.isdecimal()
        self.child.stdin.write((digits + "\n").encode("ascii"))
        await self.child.stdin.drain()
        reply = await asyncio.wait_for(self.child.stdout.readline(), 3)
        if reply.strip() != b"changed" or not windows.valid(self.window):
            raise RuntimeError("Cannot verify card refresh")


@asynccontextmanager
async def card(kind: str, digits: str):
    """Yield a live child window containing only synthetic test data."""
    if (
        kind not in ("pointer", "selection", "image", "guide", "zoom")
        or len(digits) != 4
        or not digits.isdecimal()
    ):
        raise ValueError("Use pointer, selection or image with four digits")
    env = {**os.environ, "__PYVENV_LAUNCHER__": sys.executable, "QT_QPA_PLATFORM": "windows"}
    env.pop("GOOGLE_API_KEY", None)
    env.pop("GEMINI_API_KEY", None)
    child = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-m",
        "tests.live_cards",
        kind,
        digits,
        env=env,
        cwd=ROOT,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        hwnd = int(await asyncio.wait_for(child.stdout.readline(), 8))
        identity = windows._identity(hwnd)
        if not identity or identity[0] != child.pid:
            raise RuntimeError("Cannot confirm the synthetic window owner")
        pid, tid, created, exe = identity
        yield Card(windows.Window(hwnd, pid, exe, TITLE, tid, created), child)
    finally:
        if child.returncode is None:
            child.terminate()
        await child.wait()


if __name__ == "__main__":
    _show(*sys.argv[1:])
