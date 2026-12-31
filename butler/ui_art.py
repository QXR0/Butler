"""Vector artwork and lightweight controls for the call window."""

from math import cos, exp, pi, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QCheckBox, QComboBox, QWidget

_PATHS = {
    "brand": "M4 10v4m4-8v12m4-15v18m4-14v10m4-7v4",
    "refresh": ("M20 4v6h-6M4 20v-6h6M4 9a8.5 8.5 0 0 1 16 1M20 15A8.5 8.5 0 0 1 4 14"),
    "window": "M3 4h18v16H3zM3 9h18M6 6.5h1m2 0h1",
    "headphones": (
        "M3 15v-3a9 9 0 0 1 18 0v3M3 14h4v7H5a2 2 0 0 1-2-2zM21 14h-4v7h2a2 2 0 0 0 2-2z"
    ),
    "microphone": ("M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1M12 18v4M9 22h6"),
    "muted": (
        "M2 2l20 20M9 5a3 3 0 0 1 6 0v6m-6-2v2a3 3 0 0 0 5 2M5 10v1a7 7 0 0 0 12 5"
        "M19 10v1l-.3 2M12 18v4M9 22h6"
    ),
    "call": ("M5 3h3l2 5-2 2a13 13 0 0 0 6 6l2-2 5 2v3q0 3-4 2A20 20 0 0 1 3 7Q2 3 5 3Z"),
    "hangup": ("M2 16q-1-4 2-6a19 19 0 0 1 16 0q3 2 2 6h-5l-1-3a16 16 0 0 0-8 0l-1 3Z"),
    "voice": "M3 11v2m4-6v10m5-14v18m5-14v10m4-6v2",
    "down": "M6 9l6 6 6-6",
    "shield": "M12 2 4 5v6q0 7 8 11 8-4 8-11V5Z M9 12l2 2 4-4",
}


def icon(name, color="#455c59", size=18):
    mark = name == "brand"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        + ('<rect width="24" height="24" rx="7" fill="#0a403d"/>' if mark else "")
        + f'<path d="{_PATHS[name]}" fill="none" stroke="{color}" '
        + 'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    pixmap = QPixmap(size * 3, size * 3)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter, QRectF(pixmap.rect()))
    painter.end()
    pixmap.setDevicePixelRatio(3)
    return QIcon(pixmap)


class Picker(QComboBox):
    """Keep the full device name in the popup and tooltip even on narrow screens."""

    def __init__(self, name, title):
        super().__init__()
        self.setAccessibleName(title)
        self.currentTextChanged.connect(self.setToolTip)
        self._symbol = icon(name)
        self._arrow = icon("down", size=16)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)
        self.setFixedHeight(44)

    def fill(self, items, placeholder):
        selected = self.currentData()
        self.clear()
        self.setPlaceholderText(placeholder)
        for data, title in items:
            self.addItem(title, data)
            self.setItemData(self.count() - 1, title, Qt.ItemDataRole.ToolTipRole)
        if items:
            self.setCurrentIndex(max(0, self.findData(selected)))

    def showPopup(self):
        # Long hardware identifiers should remain selectable even on a compact window.
        width = self.view().sizeHintForColumn(0) + 48
        self.view().setMinimumWidth(min(width, self.screen().availableGeometry().width() - 40))
        super().showPopup()

    def paintEvent(self, event):
        # Qt styles differ on whether they elide the current text. Reserve both icon slots.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#ffffff" if self.isEnabled() else "#f3f6f5"))
        border = "#0a7968" if self.hasFocus() else "#cad7d5"
        painter.setPen(QPen(QColor(border), 1.5 if self.hasFocus() else 1))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)
        painter.setPen(QColor("#192d2a" if self.isEnabled() else "#6b7d7b"))
        self._symbol.paint(painter, 14, 13, 18, 18)
        self._arrow.paint(painter, self.width() - 30, 14, 16, 16)
        caption = self.currentText() or self.placeholderText()
        rect = self.rect().adjusted(43, 0, -40, 0)
        label = self.fontMetrics().elidedText(caption, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter, label)

    def wheelEvent(self, event):
        # In particular, scrolling the settings must not change a live voice.
        event.ignore()


class Switch(QCheckBox):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("本地变声")
        self.setFixedSize(46, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def hitButton(self, position):
        return self.rect().contains(position)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus():
            painter.setPen(QPen(QColor("#087268"), 1))
            painter.drawRoundedRect(QRectF(1, 1, 44, 26), 13, 13)
        color = "#087268" if self.isChecked() else "#8ca3a0"
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color if self.isEnabled() else "#c4d0cf"))
        painter.drawRoundedRect(QRectF(3, 3, 40, 22), 11, 11)
        painter.setBrush(Qt.GlobalColor.white)
        painter.drawEllipse(QPointF(32 if self.isChecked() else 14, 14), 8, 8)


class Ribbon(QWidget):
    """A static decorative ribbon. No audio is sampled to draw it."""

    def paintEvent(self, event):
        width, height = self.width(), self.height()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(0, height * 0.55)
        painter.scale(width / 460, min(1.4, height / 195))
        for pen, path in self._strokes:
            painter.setPen(pen)
            painter.drawPath(path)

    def __init__(self):
        super().__init__()
        self._strokes = []
        for layer in range(2):
            for line in range(38):
                t = line / 37
                stroke = QLinearGradient(0, 0, 460, 0)
                for x, color in ((0, "#34acbc"), (0.53, "#86ffd5"), (1, "#cef995")):
                    tint = QColor(color)
                    tint.setAlpha(int((48 + 130 * t**4) * (0.46 if layer else 1)))
                    stroke.setColorAt(x, tint)
                path = QPainterPath()
                for i in range(121):
                    u = i / 120
                    a = 1 - 0.74 * abs(2 * u - 1)
                    y = a * (64 - 14 * t) * sin((3 * u - 0.48 * t + layer) * pi)
                    y += 30 * exp(-30 * (u - 0.4) ** 2) * cos((6 * u + t / 2) * pi)
                    y += (t - 0.5) * 21
                    if i:
                        path.lineTo(u * 460, y)
                    else:
                        path.moveTo(0, y)
                self._strokes.append((QPen(stroke, 0.85), path))
