"""Original vector marionette 小岚. Paint from cached parts on the Qt thread."""

from dataclasses import dataclass
from functools import lru_cache
from math import sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtSvg import QSvgRenderer

CANVAS = QRectF(0, 0, 320, 400)
BUILTIN_NAME = "小岚"


@dataclass
class Pose:
    t: float = 0
    lean: float = 0
    lift: float = 0
    tilt: float = 0
    gaze_x: float = 0
    gaze_y: float = 0
    blink: float = 0
    mouth: float = 0
    gesture: float = 0
    listen: float = 0
    think: float = 0
    happy: float = 0
    shy: float = 0
    nervous: float = 0
    surprised: float = 0
    expression: str = "neutral"
    motion: bool = True

    def rest(self):
        self.lean = self.lift = self.tilt = 0
        self.gesture = self.listen = self.think = 0


# Art coordinates use a 320 x 400 stage. Reuse the same outlines at any screen DPI.
_DEFS = """
<defs>
 <linearGradient id="hair" x1="0" y1="0" x2="0.12" y2="1">
  <stop stop-color="#efffee"/><stop offset=".34" stop-color="#96efde"/>
  <stop offset=".76" stop-color="#59cabf"/><stop offset="1" stop-color="#448ba1"/>
 </linearGradient>
 <linearGradient id="navy" x1="0" y1="0" x2="0.5" y2="1">
  <stop stop-color="#456189"/><stop offset=".7" stop-color="#2d3960"/>
  <stop offset="1" stop-color="#1b2344"/>
 </linearGradient>
 <linearGradient id="sun" x1="0" y1="0" x2=".3" y2="1">
  <stop stop-color="#fff2a1"/><stop offset=".42" stop-color="#ffc457"/>
  <stop offset="1" stop-color="#ff8547"/>
 </linearGradient>
 <linearGradient id="coat" x1="0" y1="0" x2=".1" y2="1">
  <stop stop-color="#faf8ff"/><stop offset=".64" stop-color="#fff8e4"/>
  <stop offset="1" stop-color="#d6cee4"/>
 </linearGradient>
 <radialGradient id="blush">
  <stop stop-color="#ff848a" stop-opacity=".72"/>
  <stop offset="1" stop-color="#ff9999" stop-opacity="0"/>
 </radialGradient>
</defs>"""

_BOOTS = """
<path fill="#ffddca" d="M119 312l4 40h24l3-39z M171 313l3 39h24l4-40z"/>
<path fill="url(#navy)" d="M118 328q13 5 31 1l-2 32h-23z M172 329q18 4 30-1l-5 33h-23z"/>
<path fill="none" stroke="#ffcf68" stroke-width="3" d="M121 336q10 4 25 1 M175 337q11 3 24-1"/>
<path fill="#364065" d="M149 376q0 9-12 9h-28q-15-3-9-16l47-2z M171 376q0 9 12 9h28q15-3 9-16l-47-2z"/>
<path fill="url(#sun)" d="M149 376h-50q-6-14 17-20l2-8 30 2z M171 376h50q6-14-17-20l-2-8-30 2z"/>
<path stroke="#fff6db" stroke-width="5" fill="none" d="M123 357l13 5 M197 357l-13 5"/>
<path stroke="#344268" stroke-width="2" fill="none" d="M102 364q12-5 16 9 M218 364q-12-5-16 9"/>
"""

_COAT = """
<path fill="url(#navy)" d="M110 280h100l15 42q-68 13-130 0z"/>
<path stroke="#87ded7" stroke-width="3" fill="none" d="M100 317q59 11 120 0"/>
<path fill="url(#coat)" d="M121 221l-21 80q10 14 52 10l8-9 8 9q42 4 52-10l-21-80z"/>
<path fill="#9fc2d8" stroke="none" opacity=".7"
 d="M118 254l7 25-7 23 35 5-2 3q-29 3-49-10z M202 254l-7 25 7 23-35 5 2 3q29 3 49-10z"/>
<path fill="#435981" d="M125 246l35 31 35-31z"/>
<path fill="none" stroke-width="2" d="M160 277v25 M122 283l15 6 M198 283l-15 6"/>
<circle fill="#ffb544" cx="160" cy="287" r="4" stroke-width="2"/>
<circle fill="#ffb544" cx="160" cy="299" r="4" stroke-width="2"/>
<path fill="url(#sun)" d="M111 222q47-16 98 0c18 32-17 37-48 40-28-3-67-9-50-40z"/>
<path fill="#ed6e43" stroke="none" d="M114 238q44 6 94-4-9 10-64 13l28 12q-51-5-58-21z"/>
<path fill="#fff9e4" stroke="#a94735" stroke-width="2"
 d="M160 247l4 9 10 3-10 3-4 9-4-9-10-3 10-3z"/>
"""

_SCARF = """
<path fill="url(#sun)" d="M136 238C102 217 62 249 21 228l9 22-20 10q49 22 116-8z"/>
<path fill="#e7573f" stroke="none" d="M121 241q-65 26-103 18 42 18 100-6z"/>
<path stroke-width="5" fill="none" stroke="#fffce4" d="M40 237l7 26"/>
"""

_SLEEVE = """
<path fill="#ffd8bf" d="M-10 55c-3 18 9 28 19 16q8-1 6-11l-7-9z"/>
<path fill="url(#navy)" d="M-14 52v11q13 5 28 0V52"/>
<path fill="url(#coat)" d="M-12-6C-18-3-28 46-17 54q12 7 33 1C26 49 21 5 10-6Q2-14-12-6z"/>
<path fill="#c3bddb" stroke="none" d="M-11-3C-18 17-21 39-16 49l16-2-9-5 9-30z"/>
<path fill="#ffb34f" d="M-20 39q21 7 40 0l0 9q-19 8-40 0z" stroke-width="2"/>
"""
_INDEX = """
<path fill="#ffdfc5" d="M-11 65c0 7 4 12 6 18 3 8 9 5 9-1v-8c9 2 13-8 9-10"/>
"""

_FACE = """
<path fill="url(#hair)" d="M53 142C39 55 130 33 162 38c65-9 121 44 108 114-4 31-1 56 13 71
 q-5 7-21 3l4 10q-32 0-45-13l1 8q-53-23-107-4l4-10q-21 23-56 19l2-11q-10 5-26 0c16-20 14-48 14-83z"/>
<path fill="#346583" stroke="none" d="M66 160q18 49-3 59l26-5-4 11 33-12 9 1
 q38-13 69-1l10-1 27 10-2-10 27 10q-13-39-10-59z"/>
<path fill="#ffcdba" d="M80 169c-35-23-34 26 10 29h140c44-3 45-52 10-29z"/>
<path fill="#fff0de" d="M73 153c0-50 28-76 87-76s87 26 87 76c0 56-37 77-84 80h-6c-47-3-84-24-84-80z"/>
<path fill="#ffcfb8" stroke="none" d="M74 174C62 65 115 58 171 69c62-6 85 48 73 106l-16-49-9 20-37-19
 6 13q-27-6-43-22l-11 15-28 9-3-24z"/>
<ellipse fill="url(#blush)" stroke="none" cx="100" cy="194" rx="19" ry="10"/>
<ellipse fill="url(#blush)" stroke="none" cx="220" cy="194" rx="19" ry="10"/>
<path stroke="#ec8774" stroke-width="1.6" d="M94 191l-3 6m11-6-3 6m11-6-3 6M212 191l-3 6m11-6-3 6m11-6-3 6"/>
<path fill="none" stroke="#e99882" stroke-width="1.8" d="M157 186q1 2 4 0"/>
"""

_HAIR = """
<path fill="url(#hair)" d="M76 91q-42 28-21 109l5-18q5 34 28 42c-7-36-13-46 11-103l-1 17
 q30-7 48-39c2 21 26 30 43 33l-11-20c13 17 26 20 41 20l-5-17q27 43 16 100
 c23-20 27-49 27-58l8 16c20-89-48-121-103-115z"/>
<path fill="#5bb6ba" stroke="none" opacity=".82"
 d="M107 130q16-23 43-52 6 36 31 49-31-7-34-36z M189 94l26 34q-22-6-26-34z
 M87 134q-16 53-4 82-28-31 4-82z M239 202q20-44-3-81 10 39 3 81z"/>
<path fill="#ddfff0" stroke="none"
 d="M71 104l27-6-12 13-14 5z M102 96l21-2-12 13-9 1z M158 95l16 1 8 11-16-3z
 M181 93l11 2 11 12-13-3z M225 105l27 6 3 14-21-8z"/>
<path fill="none" stroke="#377b91" stroke-width="2"
 d="M80 121q-12 21-12 42 M172 88q10 29 30 37 M250 132q7 16 4 28 M107 119l14-11"/>
<path fill="#fff5d3" stroke-width="2.4" d="M225 135l21-16q6-1 5 5l-22 16q-6 1-4-5z"/>
<path fill="#ffb04d" stroke-width="2.4" d="M232 145l19-14q5 0 4 6l-20 13q-5 1-3-5z"/>
"""

_CAP = """
<g transform="rotate(-8 160 80)">
 <path fill="url(#sun)" d="M139 33c-5-20 26-22 24-4z"/>
 <path fill="url(#navy)" d="M57 92C-7 75 71 19 159 26c64-1 103 34 111 83q-92-48-213-17z"/>
 <path fill="#7485aa" stroke="none" opacity=".72"
  d="M42 72C42 51 99 26 149 30 89 39 69 53 42 72z M55 71q5-10 25-16l-7 10z"/>
 <path fill="#283454" d="M62 81q109-47 203 11l4 19q-78-49-213-13z"/>
 <path stroke="#ffcf71" stroke-width="4" fill="none" d="M62 90q106-43 200 9"/>
 <circle fill="#ffc65a" cx="105" cy="74" r="22"/>
 <circle fill="#284266" cx="105" cy="74" r="15" stroke="#fff8cd" stroke-width="3"/>
 <path fill="url(#coat)" d="M84 69q-19-13-36-16 2 11 12 15l-8-1q4 11 14 12l-5 4q13 5 24-1z"/>
 <path fill="#ffe58c" stroke="none" d="M105 57l4 13 9 4-9 4-4 13-4-13-9-4 9-4z"/>
 <path fill="none" stroke="#a6b4d8" stroke-width="2" d="M143 33q33 1 56 21 M203 58l4 4"/>
</g>
"""


@lru_cache(maxsize=12)
def _part(data, x=0, y=0, width=320, height=400):
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x} {y} {width} {height}">'
        + _DEFS
        + '<g stroke="#272043" stroke-linecap="round" stroke-linejoin="round" stroke-width="3.5">'
        + data
        + "</g></svg>"
    )
    renderer = QSvgRenderer(svg.encode())
    if not renderer.isValid():
        raise ValueError("内置角色图层损坏")
    image = QImage(width * 3, height * 3, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        renderer.render(painter)
    return QRectF(x, y, width, height), image


def _paint_eye(p, pose, side):
    p.save()
    p.translate(160 + side * 40, 165)
    p.scale(side, 1)
    p.setBrush(Qt.BrushStyle.NoBrush)
    brow = -29 - 6 * pose.surprised - 3 * pose.listen
    worry = 6 * (pose.nervous + pose.shy)
    curve = QPainterPath(QPointF(-12, brow - worry))
    curve.quadTo(0, brow - 6, 14, brow + worry / 2)
    p.setPen(QPen(QColor("#365770"), 2.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawPath(curve)

    p.translate(0, 5 * pose.blink)
    opening = (1 - pose.blink) * (1 - 0.22 * pose.happy + 0.12 * pose.surprised)
    if opening < 0.16:
        line = QPainterPath(QPointF(-17, 3))
        line.quadTo(0, 10 - 23 * pose.happy, 20, 0)
        p.setPen(QPen(QColor("#34213e"), 4.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawPath(line)
        p.restore()
        return

    p.scale(1, opening)
    white = QPainterPath(QPointF(-19, 7))
    white.cubicTo(-21, -28, 20, -28, 21, 0)
    white.cubicTo(21, 30, -18, 30, -19, 7)
    p.fillPath(white, QColor("#fffdf5"))
    p.save()
    p.setClipPath(white)
    p.translate(-1 + side * pose.gaze_x * 6, 3 * pose.gaze_y)
    p.scale(1, 1 / opening)
    iris = QLinearGradient(0, -14, 0, 20)
    iris.setColorAt(0, QColor("#392649"))
    iris.setColorAt(0.55, QColor("#bc5c3a"))
    iris.setColorAt(1, QColor("#ffdb5a"))
    p.setBrush(iris)
    p.setPen(QPen(QColor("#472844"), 2.8))
    p.drawEllipse(QPointF(), 15, 21)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#42223b"))
    p.drawEllipse(QPointF(0, -2), 7, 13)
    p.setBrush(QColor("#ffec91"))
    p.drawEllipse(QPointF(-4, 14), 4, 2)
    p.setBrush(Qt.GlobalColor.white)
    p.drawEllipse(QPointF(-side * 6, -9), 5.3, 5.3)
    p.drawEllipse(QPointF(side * 8, 6), 2.5, 3)
    p.restore()
    lid = QPainterPath(QPointF(-20, 7))
    lid.cubicTo(-20, -18, 3, -29, 19, -19)
    lid.lineTo(28, -22)
    lid.quadTo(27, -15, 20, -14)
    lid.lineTo(27, -13)
    lid.quadTo(19, -8, 21, 3)
    lid.cubicTo(19, -21, -14, -21, -20, 7)
    p.fillPath(lid, QColor("#30203e"))
    p.restore()


def _paint_mouth(p, pose):
    p.save()
    p.translate(160 + pose.gaze_x * 2, 202)
    width = 9 + 4 * pose.happy - 4 * pose.surprised + pose.mouth * 2
    height = 16 * pose.mouth
    smile = 6 + 6 * pose.happy - 10 * pose.nervous - 7 * pose.surprised
    mouth = QPainterPath(QPointF(-width, 0))
    mouth.quadTo(0, smile - height * 0.58, width, 0)
    p.setPen(QPen(QColor("#703246"), 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(Qt.BrushStyle.NoBrush)
    if pose.mouth > 0.04:
        mouth.cubicTo(width * 0.7, height * 1.16, -width * 0.7, height * 1.16, -width, 0)
        p.setBrush(QColor("#8e3547"))
    p.drawPath(mouth)
    if pose.mouth > 0.25:
        p.setClipPath(mouth)
        p.setBrush(QColor("#ff8189"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(0, height), width * 0.85, height * 0.58)
    p.restore()


def _pivot(p, x, y, angle):
    p.translate(x, y)
    p.rotate(angle)
    p.translate(-x, -y)


def _arm(p, pose, side):
    p.save()
    p.translate(160 + 46 * side, 251)
    p.scale(side, 1)
    point = max(0, side * pose.gesture)
    angle = 17 + 3 * sin(2 * pose.t) + pose.happy * 18 if pose.motion else 17
    angle += (90 - 34 * pose.gaze_y - angle) * point
    angle += (74 - angle) * pose.listen if side == 1 else 0
    angle += (-72 - angle) * pose.think if side == -1 else 0
    p.rotate(-angle)
    p.drawImage(*_part(_SLEEVE, -28, -12, 56, 94))
    if point > 0.6:
        p.drawImage(*_part(_INDEX, -16, 55, 32, 40))
    p.restore()


def draw_companion(p, pose):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(33, 24, 56, 70))
    p.drawEllipse(QPointF(160, 380), 79 + pose.lift, 11)
    p.drawImage(*_part(_BOOTS, 90, 300, 140, 94))
    p.save()
    p.translate(pose.lean, pose.lift)
    p.save()
    if pose.motion:
        _pivot(p, 128, 241, 4 * sin(2.5 * pose.t) + pose.lift)
    p.drawImage(*_part(_SCARF, 4, 210, 140, 66))
    p.restore()
    p.drawImage(*_part(_COAT, 88, 202, 144, 136))
    for side in (-1, 1):
        if side * pose.gesture <= 0.7:
            _arm(p, pose, side)

    p.save()
    _pivot(p, 160, 226, pose.tilt)
    p.drawImage(*_part(_FACE, 30, 28, 260, 236))
    for side in (-1, 1):
        if pose.shy > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 107, 122, int(115 * pose.shy)))
            p.drawEllipse(QPointF(160 + 59 * side, 194), 17, 7)
        _paint_eye(p, pose, side)
    _paint_mouth(p, pose)
    p.drawImage(*_part(_HAIR, 34, 44, 246, 188))
    p.drawImage(*_part(_CAP, 22, 2, 264, 124))
    if pose.nervous > 0.1:
        p.setOpacity(pose.nervous)
        p.setBrush(QColor("#94efff"))
        p.setPen(QPen(QColor("#375573"), 2))
        bead = QPainterPath(QPointF(247, 158))
        bead.cubicTo(228, 190, 266, 190, 247, 158)
        p.drawPath(bead)
    p.restore()
    for side in (-1, 1):
        if side * pose.gesture > 0.7:
            _arm(p, pose, side)
    p.restore()
