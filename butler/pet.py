"""A transparent local companion. The controller supplies playback poses on the Qt thread."""

import ctypes
from ctypes import wintypes
from math import exp, hypot, sin
from pathlib import Path
from random import uniform
from time import monotonic

from PySide6.QtCore import QPoint, QRect, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPainter
from PySide6.QtWidgets import QFileDialog, QMenu, QWidget

from .pet_art import BUILTIN_NAME, CANVAS, Pose, draw_companion
from .pet_model import read_model

_W = Qt.WindowType
_EXPRESSIONS = ("happy", "shy", "nervous", "surprised")


def _physical(screen, pos):
    # Qt leaves Windows screen origins in physical pixels and scales the offsets.
    origin = screen.geometry().topLeft()
    return origin + (pos - origin) * screen.devicePixelRatio()


def _fullscreen(user, screen):
    hwnd = user.GetForegroundWindow()
    if not hwnd or hwnd == user.GetShellWindow():
        return False
    origin = wintypes.POINT()
    area = wintypes.RECT()
    if not user.GetClientRect(hwnd, ctypes.byref(area)) or not user.ClientToScreen(
        hwnd, ctypes.byref(origin)
    ):
        return False
    bounds = screen.geometry()
    size = bounds.size() * screen.devicePixelRatio()
    return QRect(origin.x, origin.y, area.right, area.bottom).contains(
        QRect(bounds.topLeft(), size).adjusted(1, 1, -1, -1)
    )


def _windows_api():
    if QGuiApplication.platformName() != "windows":
        return None
    user = ctypes.WinDLL("user32")
    user.GetForegroundWindow.restype = user.GetShellWindow.restype = wintypes.HWND
    user.GetClientRect.argtypes = wintypes.HWND, wintypes.LPRECT
    user.ClientToScreen.argtypes = wintypes.HWND, wintypes.LPPOINT
    user.SetWindowDisplayAffinity.argtypes = wintypes.HWND, wintypes.DWORD
    return user


def _within(point, area, size):
    return QPoint(
        max(area.left(), min(point.x(), area.right() - size.width() + 1)),
        max(area.top(), min(point.y(), area.bottom() - size.height() + 1)),
    )


class PetWindow(QWidget):
    hide_requested = Signal()
    passthrough_changed = Signal(bool)
    topmost_changed = Signal(bool)
    model_changed = Signal(str)
    error = Signal(str)

    def __init__(self, settings: QSettings | None = None):
        super().__init__(None, _W.Tool | _W.FramelessWindowHint | _W.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle("Butler · 桌宠")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._user = _windows_api()
        self._settings = settings if settings is not None else QSettings("Butler", "DesktopPet")
        self._drag = self._home = self._model = None
        self._pose = Pose()
        self._last = monotonic()
        self._blink = self._last + uniform(1.0, 3.5)
        self._check_at = 0
        self._covered = False
        self._dialog = None
        self.setWindowFlag(_W.WindowStaysOnTopHint, self._settings.value("top", True, type=bool))
        self.setWindowFlag(
            _W.WindowTransparentForInput, self._settings.value("pass", False, type=bool)
        )
        self._resize(self._settings.value("scale", 1.0, type=float))
        saved = self._settings.value("position")
        if isinstance(saved, QPoint):
            self.move(saved)
            self._fit()
        else:
            self._default_position()
        if path := self._settings.value("model"):
            try:
                self._model = read_model(path)
            except ValueError:
                QTimer.singleShot(0, self, self._notify_fallback)

    @property
    def model_name(self):
        return self._model.name if self._model else BUILTIN_NAME

    @property
    def passthrough(self):
        return bool(self.windowFlags() & _W.WindowTransparentForInput)

    @property
    def topmost(self):
        return bool(self.windowFlags() & _W.WindowStaysOnTopHint)

    def _toggle(self, flag, value):
        visible, pos = self.isVisible(), self.pos()
        self.setWindowFlag(flag, value)
        self.move(pos)
        if visible:
            self.show()

    def set_passthrough(self, enabled: bool):
        if enabled != self.passthrough:
            self._toggle(_W.WindowTransparentForInput, enabled)
            self._settings.setValue("pass", enabled)
            self.passthrough_changed.emit(enabled)

    def set_topmost(self, enabled: bool):
        if enabled != self.topmost:
            self._toggle(_W.WindowStaysOnTopHint, enabled)
            self._settings.setValue("top", enabled)
            self.topmost_changed.emit(enabled)

    def _resize(self, scale):
        self.scale = min(1.8, max(0.6, scale))
        self.setFixedSize(round(224 * self.scale), round(280 * self.scale))

    def set_scale(self, scale: float):
        old = self.size()
        self._resize(scale)
        self.move(
            self.pos() + QPoint((old.width() - self.width()) // 2, old.height() - self.height())
        )
        self._settings.setValue("scale", self.scale)
        self._remember()

    def _fit(self):
        screen = (
            QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        )
        if screen:
            dest = _within(self.pos(), screen.availableGeometry(), self.size())
            if dest != self.pos():
                self.move(dest)

    def _remember(self):
        self._home = None
        self._fit()
        self._settings.setValue("position", self.pos())

    def _default_position(self):
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.right() - self.width() - 20, area.bottom() - self.height())
        self._fit()

    def reset_position(self):
        self._default_position()
        self._remember()

    def avoid_target(self, target):
        if self._drag is not None:
            return
        if target is None:
            if self._home is not None:
                self.move(self._home)
                self._home = None
                self._fit()
            return
        screen = self.screen()
        pos = _physical(screen, self.pos())
        bounds = QRect(pos, self.size() * screen.devicePixelRatio())
        margin = round(96 * screen.devicePixelRatio())
        if bounds.adjusted(-margin, -margin, margin, margin).contains(QPoint(*target)):
            if self._home is None:
                self._home = self.pos()
            area = screen.availableGeometry()
            opposite = (
                area.left() if target[0] > _physical(screen, area.center()).x() else area.right()
            )
            self.move(_within(QPoint(opposite, self.y()), area, self.size()))

    def _notify_fallback(self):
        self.error.emit("角色包不可用，已恢复内置角色小岚。")

    def load_model(self, path):
        model = read_model(path)
        self._model = model
        self._settings.setValue("model", str(Path(path).absolute()))
        self._settings.remove("builtin")
        self.model_changed.emit(model.name)
        self.update()
        return model.name

    def reset_model(self):
        self._model = None
        self._settings.remove("model")
        self._settings.setValue("builtin", True)
        self.model_changed.emit(self.model_name)
        self.update()

    def choose_model(self):
        if self._dialog is None:
            dialog = QFileDialog(self, "载入本机角色包")
            dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
            dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
            dialog.setNameFilter("Butler 角色清单 (*.json)")
            dialog.fileSelected.connect(self._selected)
            dialog.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
            self._dialog = dialog
        self._dialog.show()
        self._dialog.raise_()

    def _selected(self, path):
        try:
            self.load_model(path)
        except ValueError as exc:
            self.error.emit(str(exc))

    def set_motion(self, enabled: bool):
        self._pose.motion = enabled
        if not enabled:
            self._pose.rest()
        self.update()

    def set_pose(
        self, mode: str, mouth: float, expression: str, target: tuple | None, *, gaze=True
    ):
        if not self.isVisible():
            return
        now = monotonic()
        if now >= self._check_at:
            self._check_at = now + 0.5
            if self._drag is None:
                self._fit()
            covered = bool(self._user and _fullscreen(self._user, self.screen()))
            if covered != self._covered:
                self._covered = covered
                self.update()
        if self._covered:
            return
        self.avoid_target(target)
        if not gaze:
            target = None
        pose = self._pose
        dt = min(now - self._last, 0.25)
        self._last = now
        pose.t += dt
        t = pose.t
        if now - self._blink >= 0.17:
            self._blink = now + uniform(2.7, 6.2)
        pose.blink = max(0.0, min(1.0, (0.085 - abs(now - self._blink - 0.085)) / 0.06))
        pose.mouth = min(1.0, max(0.0, mouth))
        pose.expression = expression if expression in _EXPRESSIONS else "neutral"
        blend = 1 - exp(-dt * 11)
        for name in _EXPRESSIONS:
            current = getattr(pose, name)
            setattr(pose, name, current + ((name == pose.expression) - current) * blend)
        pose.listen += ((mode == "listening" and not target) - pose.listen) * blend
        pose.think += ((mode == "thinking" and not target) - pose.think) * blend
        gesture = 0
        if target:
            origin = _physical(self.screen(), self.geometry().center())
            dx, dy = target[0] - origin.x(), target[1] - origin.y()
            dist = max(1.0, hypot(dx, dy))
            gx, gy = dx / dist, dy / dist
            gesture = -1 if dx < 0 else 1
        else:
            gx = 0.27 * sin(1.3 * t) + 0.6 * pose.think - 0.55 * pose.shy
            gy = 0.17 * sin(1.8 * t) - 0.7 * pose.think + 0.5 * pose.shy
        pose.gesture += (gesture - pose.gesture) * blend
        pose.gaze_x += (gx - pose.gaze_x) * blend
        pose.gaze_y += (gy - pose.gaze_y) * blend
        pose.lean = 2.6 * sin(1.5 * t) + 2 * pose.gesture
        pose.tilt = 1.4 * sin(1.6 * t) + 4 * pose.gaze_x + 3 * pose.listen - 3 * pose.think
        pose.lift = 2.1 * sin(2 * t) - 2 * pose.surprised - 1.4 * pose.mouth
        if not pose.motion:
            pose.rest()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._fit()
        if self._user:
            self._user.SetWindowDisplayAffinity(int(self.winId()), 0x11)

    def hideEvent(self, event):
        # A hidden companion may miss interruption and disconnect ticks.
        self._pose = Pose(t=self._pose.t, motion=self._pose.motion)
        self._drag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().hideEvent(event)

    def paintEvent(self, event):
        if self._covered:
            return
        try:
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.scale(self.width() / CANVAS.width(), self.height() / CANVAS.height())
                if self._model:
                    self._model.draw(painter, self._pose)
                else:
                    draw_companion(painter, self._pose)
        except Exception:
            if self._model:
                self.reset_model()
                self._notify_fallback()
            else:
                self._hide()
                self.error.emit("桌宠绘制失败，已隐藏桌宠。")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag is not None:
            self.move(event.globalPosition().toPoint() - self._drag)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            self._drag = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._remember()
            event.accept()

    def wheelEvent(self, event):
        self.set_scale(self.scale + event.angleDelta().y() / 1200)
        event.accept()

    def _hide(self):
        self.hide()
        self.hide_requested.emit()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addSection("桌宠 · " + self.model_name)
        menu.addAction("载入本机角色…", self.choose_model)
        menu.addAction("恢复小岚", self.reset_model)
        menu.addSeparator()
        menu.addAction("放大", lambda: self.set_scale(self.scale + 0.1))
        menu.addAction("缩小", lambda: self.set_scale(self.scale - 0.1))
        menu.addAction("重置位置", self.reset_position)
        top = menu.addAction("保持置顶")
        top.setCheckable(True)
        top.setChecked(self.topmost)
        top.toggled.connect(self.set_topmost)
        menu.addAction("点击穿透（从主窗口恢复）", lambda: self.set_passthrough(True))
        menu.addSeparator()
        menu.addAction("隐藏桌宠", self._hide)
        menu.popup(event.globalPos())
