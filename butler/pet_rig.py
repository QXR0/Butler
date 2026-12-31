"""Two cutout sprites joined at the neck with a procedural anime face."""

from dataclasses import dataclass, field
from math import isfinite, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from .pet_art import CANVAS, Pose


def _pen(color, width):
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)


def _curve(p, color, width, start, control, end):
    path = QPainterPath(QPointF(*start))
    path.quadTo(*control, *end)
    p.setPen(_pen(color, width))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)


def _eye(p, pose, side, iris_color):
    # Local coordinates use a 60-unit eye. Positive x always points toward the ear.
    p.save()
    p.scale(side, 1)
    stress = pose.nervous + 0.55 * pose.shy
    y = -48 - 6 * pose.surprised + 4 * pose.happy
    _curve(p, "#9a5967", 3.7, (-15, y - 7 * stress), (-1, y - 6), (14, y + 8 * stress))
    lid = (1 - pose.blink) * (1 - 0.3 * pose.happy - 0.12 * pose.shy + 0.08 * pose.surprised)
    p.translate(0, 10 * (1 - lid))
    if lid < 0.17:
        _curve(p, "#372139", 6.0, (-28, 2), (1, 13 - 26 * pose.happy), (35, -4))
        p.restore()
        return
    p.scale(1, lid)
    sclera = QPainterPath(QPointF(-28, 12))
    sclera.cubicTo(-31, -31, 19, -39, 31, -11)
    sclera.cubicTo(34, 22, 9, 31, -20, 21)
    sclera.quadTo(-27, 18, -28, 12)
    white = QLinearGradient(0, -20, 0, 12)
    white.setColorAt(0, QColor("#d5aeb9"))
    white.setColorAt(0.42, QColor("#fff8ef"))
    white.setColorAt(1, QColor("#ffffff"))
    p.fillPath(sclera, white)
    p.save()
    p.setClipPath(sclera)
    p.translate(-4 + side * pose.gaze_x * 8, pose.gaze_y * 5)
    p.scale(1 - 0.08 * pose.surprised, (1 - 0.08 * pose.surprised) / lid)
    iris = QLinearGradient(0, -18, 0, 24)
    iris.setColorAt(0, QColor("#37223f"))
    iris.setColorAt(0.38, iris_color.darker(256))
    iris.setColorAt(0.76, iris_color)
    iris.setColorAt(1, iris_color.lighter(166))
    p.setBrush(iris)
    p.setPen(_pen("#35243f", 2.6))
    p.drawEllipse(QPointF(0, -2), 21, 28)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#242641"))
    p.drawEllipse(QPointF(0, -4), 10.5, 16)
    p.setBrush(iris_color.lighter(154))
    p.drawEllipse(QPointF(-4, 17), 7, 3)
    p.setBrush(Qt.GlobalColor.white)
    p.drawEllipse(QPointF(-side * 10, -11), 7.2, 6.7)
    p.drawEllipse(QPointF(side * 13, 10), 3, 3.2)
    p.restore()
    _curve(p, "#a55d65", 1.6, (-20, -23), (3, -43), (25, -28))
    _curve(p, "#aa666a", 2.2, (10, 23), (23, 20), (27, 13))
    lash = QPainterPath(QPointF(-29, 11))
    lash.cubicTo(-29, -17, -8, -34, 18, -28)
    lash.quadTo(31, -23, 36, -29)
    lash.lineTo(32, -21)
    lash.lineTo(40, -23)
    lash.quadTo(32, -11, 30, 2)
    lash.cubicTo(25, -26, -16, -30, -29, 11)
    p.fillPath(lash, QColor("#362237"))
    p.restore()


def _mouth(p, pose):
    width = 18 + 5 * pose.happy - 8 * pose.surprised + 3 * pose.mouth
    smile = 4 + 7 * pose.happy - 10 * pose.nervous - 5 * pose.surprised
    if pose.mouth <= 0.04:
        _curve(p, "#894b56", 2.8, (-width, 0), (0, smile), (width, -1))
        return
    height = 4 + pose.mouth * 31
    lips = QPainterPath(QPointF(-width, 0))
    lips.quadTo(0, smile - 0.42 * height, width, 0)
    lips.cubicTo(width * 0.8, height, -width * 0.8, height, -width, 0)
    p.setPen(_pen("#783849", 3.0))
    p.setBrush(QColor("#953448"))
    p.drawPath(lips)
    p.setClipPath(lips)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ff8492"))
    p.drawEllipse(QPointF(0, height * 0.97), width, height * 0.61)
    if pose.mouth > 0.5:
        p.setBrush(QColor("#fff5e9"))
        p.drawEllipse(QPointF(0, -height * 0.23), width * 0.88, 6)


@dataclass
class Rig:
    name: str
    atlas: QImage
    head: QRectF
    body: QRectF
    chin: QPointF
    neck: QPointF
    head_scale: float
    eyes: QPointF
    eye_gap: float
    eye_width: float
    nose: QPointF
    mouth: QPointF
    eye_color: QColor
    _surface: QImage = field(default_factory=QImage, init=False)

    def _face(self, p, pose):
        scale = self.eye_width / 60
        for side in (-1, 1):
            p.save()
            p.translate(self.eyes.x() + side * self.eye_gap / 2, self.eyes.y())
            p.scale(scale, scale)
            blush = QRadialGradient(10 * side, 36, 34)
            blush.setColorAt(0, QColor(255, 95, 111, int(46 + 110 * pose.shy)))
            blush.setColorAt(1, QColor(255, 118, 125, 0))
            p.fillRect(QRectF(10 * side - 34, 2, 68, 68), blush)
            _eye(p, pose, side, self.eye_color)
            p.restore()
        p.save()
        p.translate(self.nose)
        p.scale(scale, scale)
        _curve(p, "#c78d85", 2.5, (-3, -2), (0, 1), (2, 0))
        p.restore()
        p.save()
        p.translate(self.mouth)
        p.scale(scale, scale)
        _mouth(p, pose)
        p.restore()

    def draw(self, painter, pose: Pose):
        # Bilinear sampling alone loses thin strokes on small desktop windows.
        physical = painter.deviceTransform().mapRect(CANVAS).size().toSize()
        if physical.height() > 720 or physical.isEmpty():
            self._paint(painter, pose)
            return
        size = physical * 2
        if self._surface.size() != size:
            self._surface = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        self._surface.fill(Qt.GlobalColor.transparent)
        with QPainter(self._surface) as stage:
            stage.setRenderHint(QPainter.RenderHint.Antialiasing)
            stage.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            stage.scale(size.width() / CANVAS.width(), size.height() / CANVAS.height())
            self._paint(stage, pose)
        painter.drawImage(CANVAS, self._surface)

    def _paint(self, p, face):
        pose = face if face.motion else Pose()
        upper = (self.chin.y() - self.head.top()) * self.head_scale
        height = upper + self.body.bottom() - self.neck.y()
        factor = min(
            384 / height, 308 / max(self.body.width(), self.head.width() * self.head_scale)
        )
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(31, 18, 58, 43))
        p.drawEllipse(QPointF(160, 391), 27, 4)
        p.translate(CANVAS.center().x(), 395)
        p.scale(factor, factor)
        p.rotate(0.30 * pose.lean + 0.55 * pose.think - 0.65 * pose.gesture)
        p.shear(-pose.listen * 0.005 - pose.nervous * 0.004 * sin(8 * pose.t), 0)
        p.scale(1, 1 - pose.lift * 0.0021)
        p.translate(-self.neck.x(), -self.body.bottom())
        p.drawImage(self.body, self.atlas, self.body)
        p.translate(self.neck)
        p.rotate(pose.tilt + 3 * pose.shy - 1.5 * pose.mouth + 2 * pose.listen - 3 * pose.think)
        p.scale(self.head_scale, self.head_scale)
        p.translate(
            -self.chin.x() + self.eye_width * 0.08 * pose.gaze_x,
            -self.chin.y()
            + self.eye_width
            * (
                0.08 * pose.gaze_y
                + 0.05 * sin(1.6 * pose.t)
                + 0.11 * pose.shy
                - 0.05 * pose.surprised
                + 0.04 * pose.mouth
            ),
        )
        p.drawImage(self.head, self.atlas, self.head)
        self._face(p, face)
        p.restore()


def read_rig(name: str, atlas: QImage, data: dict) -> Rig:
    def values(key, n):
        value = data.get(key)
        if n == 1:
            value = [value]
        if (
            not isinstance(value, list)
            or len(value) != n
            or not all(type(v) in (int, float) and 0 <= v <= 2048 and isfinite(v) for v in value)
        ):
            raise ValueError("角色图集缺少有效的矩形、关节或面部坐标。")
        return value

    def point(key, rect):
        result = QPointF(*values(key, 2))
        if not rect.contains(result):
            raise ValueError("关节或面部坐标超出图层范围。")
        return result

    head, body = (QRectF(*values(key, 4)) for key in ("head", "body"))
    if any(
        min(r.width(), r.height()) < 1 or not QRectF(atlas.rect()).contains(r) for r in (head, body)
    ) or head.intersects(body):
        raise ValueError("头部和身体必须在图集内且互不重叠。")
    scale, gap, width = (values(key, 1)[0] for key in ("head_scale", "eye_gap", "eye_width"))
    color = data.get("eye_color")
    if not isinstance(color, str) or not QColor.isValidColorName(color):
        raise ValueError("缺少有效的瞳色。")
    if not (0.05 <= scale <= 5 and 1 <= width < gap and width + gap <= head.width()):
        raise ValueError("头部比例或眼睛间距无效。")
    chin, neck = point("chin", head), point("neck", body)
    eyes, nose, mouth = (point(key, head) for key in ("eyes", "nose", "mouth"))
    if (
        neck.y() >= body.bottom()
        or not (eyes.y() < nose.y() < mouth.y() < chin.y())
        or min(eyes.x() - head.left(), head.right() - eyes.x()) < (width + gap) / 2
    ):
        raise ValueError("请检查五官与颈部锚点的相对位置。")
    return Rig(
        name,
        atlas,
        head,
        body,
        chin,
        neck,
        scale,
        eyes,
        gap,
        width,
        nose,
        mouth,
        QColor(color),
    )
