"""Short-lived visual hints. All public rectangles are half-open physical LTRB."""

from math import ceil, floor
from time import monotonic

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from . import windows
from .guide_watch import Watch

_LIFETIME = 5.0
_FADE = 0.4


def _rect(value):
    return (
        isinstance(value, (tuple, list))
        and len(value) == 4
        and all(type(x) is int and -(2**31) <= x < 2**31 for x in value)
        and value[0] < value[2]
        and value[1] < value[3]
    )


def _size(rect):
    return rect[2] - rect[0], rect[3] - rect[1]


def _inside(bounds, rect):
    return (
        _rect(bounds)
        and _rect(rect)
        and bounds[0] <= rect[0]
        and bounds[1] <= rect[1]
        and bounds[2] >= rect[2]
        and bounds[3] >= rect[3]
    )


def map_box(bounds, crop, box) -> tuple | None:
    """Map Gemini [ymin,xmin,ymax,xmax] in thousandths of this JPEG.

    Normalization cancels the JPEG resize on each axis. Restore the physical
    crop offset before adding the DWM frame's virtual desktop origin.
    """
    if (
        not _rect(bounds)
        or not _inside((0, 0, *_size(bounds)), crop)
        or not isinstance(box, (tuple, list))
        or len(box) != 4
        or not all(type(x) in (int, float) and 0 <= x <= 1000 for x in box)
    ):
        return None
    top, left, bottom, right = box
    w, h = _size(crop)
    x, y = bounds[0] + crop[0], bounds[1] + crop[1]
    rect = (
        x + round(left * w / 1000),
        y + round(top * h / 1000),
        x + round(right * w / 1000),
        y + round(bottom * h / 1000),
    )
    return rect if _rect(rect) else None


def _tile(area: QRectF, screen: QRect, ratio: float):
    # Qt keeps each monitor's physical Windows origin, scaling only local
    # offsets. A single global division would land in gaps between screens.
    x, y = screen.x(), screen.y()
    part = area.intersected(QRectF(x, y, screen.width() * ratio, screen.height() * ratio))
    if part.isEmpty():
        return None
    dx, dy = floor((part.left() - x) / ratio), floor((part.top() - y) / ratio)
    width = ceil((part.right() - x) / ratio) - dx
    height = ceil((part.bottom() - y) / ratio) - dy
    return QRect(x + dx, y + dy, width, height), QPointF(
        x + floor(dx * ratio + 0.5), y + floor(dy * ratio + 0.5)
    )


def _shape(frame, rect, style, scale):
    path = QPainterPath()
    target = QRectF(*rect[:2], *_size(rect))
    if style == "arrow":
        # Approach from the side with most room, leaving the label legible.
        gaps = (rect[0] - frame[0], rect[1] - frame[1], frame[2] - rect[2], frame[3] - rect[3])
        side = gaps.index(max(gaps))
        normal = QPointF(*[(-1, 0), (0, -1), (1, 0), (0, 1)][side])
        cross = QPointF(-normal.y(), normal.x())
        length = min(gaps[side] - 5 * scale, 64 * scale)
        if length >= 22 * scale:
            edge = target.center() + normal * (_size(rect)[side % 2] / 2)
            tip = edge + normal * (5 * scale)
            path.moveTo(edge + normal * length)
            path.lineTo(tip)
            wing = min(13 * scale, length / 3)
            path.moveTo(tip + normal * wing + cross * wing * 0.8)
            path.lineTo(tip)
            path.lineTo(tip + normal * wing - cross * wing * 0.8)
            return path
    pad = (4 if style == "highlight" else 7) * scale
    marker = target.adjusted(-pad, -pad, pad, pad)
    inset = 4 * scale
    marker = marker.intersected(
        QRectF(*frame[:2], *_size(frame)).adjusted(inset, inset, -inset, -inset)
    )
    if style == "highlight":
        path.addRoundedRect(marker, pad, pad)
    else:
        path.addEllipse(marker)
    return path


class _Mark(QWidget):
    def __init__(self, screen):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setScreen(screen)
        self.alpha = 1.0
        self.path = QPainterPath()

    def place(self, tile, path, scale, filled, clip):
        geometry, origin = tile
        self.path = path.translated(-origin)
        self.clip = clip.translated(-origin)
        self.scale = scale
        self.filled = filled
        self.setGeometry(geometry)
        self.show()
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(1 / self.devicePixelRatioF(), 1 / self.devicePixelRatioF())
            p.setOpacity(self.alpha)
            p.setClipRect(self.clip)
            if self.filled:
                p.fillPath(self.path, QColor(0, 239, 179, 58))
            for width, color in ((6, "#093632"), (3, "#71ffd4")):
                pen = QPen(QColor(color), width * self.scale)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.strokePath(self.path, pen)


class GuideOverlay(QObject):
    """One mark per authorized request, rendered in small monitor-local windows."""

    target_changed = Signal(object)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._marks = {}
        self._watch = Watch()
        self.destroyed.connect(self._watch.close)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._update)
        self._current = None
        app = QApplication.instance()
        app.aboutToQuit.connect(self.clear)
        app.screenAdded.connect(self.clear)
        app.screenRemoved.connect(self.clear)

    def show_target(self, window: windows.Window, bounds: tuple, rect: tuple, style: str) -> bool:
        self.clear()
        if style not in ("circle", "arrow", "highlight") or not _inside(bounds, rect):
            return False
        width, height = _size(rect)
        if width * height > 16 * 1024 * 1024:
            return False
        self._bounds, self._rect = tuple(bounds), tuple(rect)
        self._style = style
        self._end = monotonic() + _LIFETIME
        if not self._watch.start(window):
            self.clear()
            return False
        self._timer.start(20)
        return self._update()

    def clear(self):
        self._timer.stop()
        self._watch.close()
        for mark in self._marks.values():
            mark.hide()
            mark.deleteLater()
        self._marks.clear()
        if self._current is not None:
            self._current = None
            self.target_changed.emit(None)

    def _update(self):
        if not self._timer.isActive():
            return False
        remaining = self._end - monotonic()
        frame = self._watch.bounds()
        if not _rect(frame) or _size(frame) != _size(self._bounds) or remaining <= 0:
            self.clear()
            return False
        dx, dy = frame[0] - self._bounds[0], frame[1] - self._bounds[1]
        left, top, right, bottom = self._rect
        rect = left + dx, top + dy, right + dx, bottom + dy
        if not self._watch.visible(rect):
            self.clear()
            return False
        if rect != self._current:
            if not self._draw(frame, rect):
                self.clear()
                return False
            self._current = rect
            self.target_changed.emit(((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2))
        if remaining < _FADE:
            for mark in self._marks.values():
                mark.alpha = remaining / _FADE
                mark.update()
        return True

    def _draw(self, frame, rect):
        screens = QApplication.screens()
        target = QRectF(*rect[:2], *_size(rect))
        for screen in screens:
            ratio = screen.devicePixelRatio()
            if _tile(target, screen.geometry(), ratio):
                break
        else:
            return False
        path = _shape(frame, rect, self._style, ratio)
        if path.isEmpty():
            return False
        pad = 4 * ratio
        clip = QRectF(*frame[:2], *_size(frame))
        area = path.boundingRect().adjusted(-pad, -pad, pad, pad).intersected(clip)
        for screen in screens:
            tile = _tile(area, screen.geometry(), screen.devicePixelRatio())
            if not tile:
                if mark := self._marks.pop(screen, None):
                    mark.hide()
                    mark.deleteLater()
                continue
            if screen not in self._marks:
                mark = self._marks[screen] = _Mark(screen)
                self.destroyed.connect(mark.deleteLater)
            self._marks[screen].place(tile, path, ratio, self._style == "highlight", clip)
        return bool(self._marks)
