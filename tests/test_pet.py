"""Offscreen only. No microphone, network, desktop capture or real settings."""

import json
import os
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from butler import pet
from butler.pet_art import Pose
from butler.pet_model import read_model


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def companion(app, settings):
    window = pet.PetWindow(settings)
    window.show()
    app.processEvents()
    yield window
    window.close()
    window.deleteLater()
    app.processEvents()


def _layer(path, color, y, width=100):
    image = QImage(width, 100, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.fillRect(10, y, 80, 12, QColor(color))
    assert image.save(str(path))


@pytest.fixture
def bundle(tmp_path):
    layers = {}
    for key, color, y in [
        ("base", "white", 10),
        ("eyes", "blue", 30),
        ("blink", "red", 30),
        ("closed", "green", 50),
        ("half", "cyan", 50),
        ("open", "magenta", 50),
        ("happy", "orange", 70),
    ]:
        layers[key] = f"{key}.png"
        _layer(tmp_path / layers[key], color, y)
    path = tmp_path / "model.json"
    path.write_text(
        json.dumps({"format": "butler-png-1", "name": "图层测试", "layers": layers}),
        encoding="utf-8",
    )
    return path


def test_visible_translucent_no_focus_and_drag_restore(app, companion, settings):
    window = companion
    assert window.topmost and not window.passthrough
    assert window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert window.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert window.windowFlags() & Qt.WindowType.FramelessWindowHint
    image = window.grab().toImage()
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(image.rect().center()).alpha() == 255
    start = window.pos()
    center = window.rect().center()
    QTest.mousePress(window, Qt.MouseButton.LeftButton, pos=center)
    QTest.mouseMove(window, center - QPoint(45, 90))
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, pos=center)
    assert window.pos() == start - QPoint(45, 90)
    window.set_scale(0.9)
    window.set_topmost(False)
    changes = []
    window.passthrough_changed.connect(changes.append)
    window.set_passthrough(True)
    assert window.passthrough and window.isVisible() and changes == [True]
    window.hide()
    other = pet.PetWindow(settings)
    try:
        assert not other.topmost and other.passthrough
        assert other.pos() == window.pos()
        assert other.size() == window.size()
        other.set_passthrough(False)
        other.show()
        assert other.isVisible() and not other.passthrough
        other.set_scale(100)
        assert other.scale == 1.8
        other.set_scale(0.01)
        assert other.scale == 0.6
    finally:
        other.close()
    window.set_passthrough(False)
    assert not window.isVisible() and changes == [True, False]


def test_offscreen_repair_and_mixed_dpi(app, settings):
    settings.setValue("position", QPoint(-99999, 50000))
    window = pet.PetWindow(settings)
    try:
        assert window.screen().availableGeometry().contains(window.geometry())
    finally:
        window.close()
    display = SimpleNamespace(
        geometry=lambda: QRect(-1920, 200, 1280, 720), devicePixelRatio=lambda: 1.5
    )
    assert pet._physical(display, QPoint(-1620, 400)) == QPoint(-1470, 500)


def test_gaze_and_avoidance_never_overwrite_position(companion, settings, monkeypatch):
    clock = companion._last
    monkeypatch.setattr(pet, "monotonic", lambda: clock)
    origin = companion.pos()
    saved = settings.value("position")
    target = pet._physical(companion.screen(), companion.geometry().center())
    clock += 0.25
    companion.set_pose("speaking", 1, "happy", target.toTuple())
    assert companion.pos() != origin
    assert companion._pose.gaze_x > 0 and companion._pose.gesture > 0
    assert companion._pose.mouth == 1
    clock += 0.033
    companion.set_pose("listening", 0, "neutral", None)
    assert companion._pose.mouth == 0
    assert companion.pos() == origin
    assert settings.value("position") == saved
    clock += 0.4
    companion.set_pose("listening", 0, "neutral", None)
    assert companion._pose.listen > 0.9 and abs(companion._pose.gesture) < 0.1


def test_distinct_expressions_blink_and_fullscreen_pause(companion, monkeypatch):
    clock = companion._last
    monkeypatch.setattr(pet, "monotonic", lambda: clock)
    initial = companion.grab().toImage()
    clock += 0.3
    for expression in ("happy", "shy", "nervous", "surprised"):
        companion.set_pose("speaking", 0.75, expression, (-1000, -1000))
        assert getattr(companion._pose, expression) > 0.9
        assert companion.grab().toImage() != initial
        clock += 0.25
    clock = companion._blink + 0.08
    companion.set_pose("thinking", 0, "neutral", None)
    assert companion._pose.blink > 0.9
    assert companion.grab().toImage() != initial
    monkeypatch.setattr(companion, "_user", object())
    monkeypatch.setattr(pet, "_fullscreen", lambda *_: True)
    clock += 1
    companion.set_pose("idle", 0, "neutral", None)
    assert companion.grab().toImage().pixelColor(companion.rect().center()).alpha() == 0
    monkeypatch.setattr(pet, "_fullscreen", lambda *_: False)
    clock += 1
    companion.set_pose("idle", 0, "neutral", None)
    assert companion.grab().toImage().pixelColor(companion.rect().center()).alpha() == 255


def test_local_layers_blink_expression_and_three_mouth_shapes(bundle):
    model = read_model(bundle.parent)
    for level, expected in [(0, "green"), (0.3, "cyan"), (0.85, "magenta")]:
        image = QImage(320, 400, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            model.draw(painter, Pose(blink=level, mouth=level, expression="happy"))
        assert image.pixelColor(160, 155) == QColor("blue" if level <= 0.5 else "red")
        assert image.pixelColor(160, 215) == QColor(expected)
        assert image.pixelColor(160, 275) == QColor("orange")


def test_model_switch_is_atomic_and_falls_back_on_restart(app, companion, settings, bundle):
    names = []
    companion.model_changed.connect(names.append)
    assert companion.load_model(bundle) == "图层测试"
    assert names == ["图层测试"]
    assert companion.grab().toImage().pixelColor(112, 150).name() == QColor("green").name()
    bundle.unlink()
    with pytest.raises(ValueError):
        companion.load_model(bundle)
    assert companion.model_name == "图层测试"
    other = pet.PetWindow(settings)
    try:
        errors = []
        other.error.connect(errors.append)
        app.processEvents()
        assert other.model_name == "小岚" and errors
    finally:
        other.close()
    companion.reset_model()
    assert names == ["图层测试", "小岚"]
    assert not settings.contains("model")
    assert settings.value("builtin", type=bool)


@pytest.mark.parametrize(
    "filename",
    ["../secret.png", "D:/secret.png", r"\\server\asset.png", "secret.png:ads.png", "x.py", 1],
)
def test_reject_external_and_non_png_references(bundle, filename):
    data = json.loads(bundle.read_text(encoding="utf-8"))
    data["layers"]["base"] = filename
    bundle.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="同目录"):
        read_model(bundle)


@pytest.mark.parametrize("fault", ["mismatch", "empty", "corrupt", "oversized", "invalid_json"])
def test_corrupt_bundles_fail_locally(bundle, fault):
    layer = bundle.parent / "open.png"
    if fault == "mismatch":
        _layer(layer, "blue", 50, width=110)
    elif fault == "empty":
        _layer(layer, "transparent", 50)
    elif fault == "corrupt":
        layer.write_bytes(b"not an image")
    elif fault == "oversized":
        _layer(layer, "green", 50, width=2049)
    else:
        bundle.write_bytes(b"not a manifest")
    with pytest.raises(ValueError):
        read_model(bundle)


def test_paint_fault_hides_only_character(companion, monkeypatch):
    def broken(*args):
        raise RuntimeError

    monkeypatch.setattr(pet, "draw_companion", broken)
    errors = []
    companion.error.connect(errors.append)
    hidden = []
    companion.hide_requested.connect(lambda: hidden.append(True))
    companion.repaint()
    assert hidden and errors and not companion.isVisible()


def test_context_menu_hide_resets_stale_mouth_and_emits_visibility(app, companion):
    companion.set_pose("speaking", 1, "surprised", None)
    hidden = []
    companion.hide_requested.connect(lambda: hidden.append(True))
    point = companion.rect().center()
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, companion.mapToGlobal(point))
    app.sendEvent(companion, event)
    menu = companion.findChild(QMenu)
    assert menu and menu.isVisible()
    hide = next(action for action in menu.actions() if action.text() == "隐藏桌宠")
    hide.trigger()
    menu.close()
    assert hidden == [True] and not companion.isVisible()
    companion.show()
    assert companion._pose.mouth == 0 and companion._pose.expression == "neutral"


def test_picker_failure_keeps_previous_pose_available(companion, bundle):
    errors = []
    companion.error.connect(errors.append)
    companion._selected(str(bundle))
    assert companion.model_name == "图层测试"
    companion._selected(str(bundle.parent / "absent.json"))
    assert errors and companion.model_name == "图层测试"
    companion.set_pose("speaking", 0.5, "happy", None)
    assert companion._pose.mouth == 0.5


@pytest.fixture
def rig(tmp_path):
    tmp_path = tmp_path / "rig"
    tmp_path.mkdir()
    # A geometric test figure deliberately independent of any user artwork.
    image = QImage(450, 480, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.fillRect(20, 30, 160, 190, QColor("#ffe2ce"))
        painter.fillRect(275, 20, 100, 420, QColor("#6b97c8"))
    assert image.save(str(tmp_path / "sprites.png"))
    manifest = {
        "format": "butler-rig-1",
        "name": "示例",
        "atlas": "sprites.png",
        "head": [0, 0, 200, 240],
        "body": [200, 0, 250, 460],
        "chin": [100, 210],
        "neck": [325, 24],
        "head_scale": 1,
        "eyes": [100, 112],
        "eye_gap": 68,
        "eye_width": 36,
        "nose": [100, 146],
        "mouth": [100, 168],
        "eye_color": "#2fc1ff",
    }
    path = tmp_path / "model.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_rig_pose_drives_face_and_body(companion, rig):
    assert companion.load_model(rig) == "示例"
    model = read_model(rig)

    def render(pose):
        image = QImage(320, 400, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            model.draw(painter, pose)
        return image

    rest = render(Pose())
    assert rest.pixelColor(160, 300) == QColor("#6b97c8")
    assert rest.pixelColor(0, 0).alpha() == 0
    for pose in (Pose(blink=1), Pose(mouth=1), Pose(shy=1), Pose(gaze_x=-1), Pose(tilt=5)):
        changed = render(pose)
        assert changed != rest
        assert changed.copy(0, 250, 320, 150) == rest.copy(0, 250, 320, 150)
    assert render(Pose(lean=3)).copy(0, 250, 320, 150) != rest.copy(0, 250, 320, 150)


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("head", [10, 0, 200, 240]),
        ("body", [200, 0, 700, 600]),
        ("eyes", [1, 1]),
        ("mouth", [100, 80]),
        ("neck", [325, 460]),
        ("eye_gap", False),
        ("eye_color", "bad-color"),
        ("head_scale", float("nan")),
        ("atlas", "../sprites.png"),
    ],
)
def test_invalid_rig_rejected_before_model_switch(rig, companion, key, bad):
    data = json.loads(rig.read_text(encoding="utf-8"))
    data[key] = bad
    rig.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        companion.load_model(rig)
    assert companion.model_name == "小岚"


@pytest.mark.parametrize("kind", ["builtin", "layers", "rig"])
def test_resting_body_retains_blink_gaze_expression_and_mouth(
    kind, companion, settings, bundle, rig, monkeypatch
):
    companion.reset_model()
    assert settings.value("builtin", type=bool)
    if kind != "builtin":
        companion.load_model(bundle if kind == "layers" else rig)
        assert not settings.contains("builtin")
    clock = companion._last
    monkeypatch.setattr(pet, "monotonic", lambda: clock)
    companion.set_motion(False)
    companion.hide()
    companion.show()
    first = companion.grab().toImage()
    clock = companion._blink + 0.08
    companion.set_pose("speaking", 0.95, "happy", (-5000, 0))
    pose = companion._pose
    assert pose.mouth == 0.95 and pose.blink > 0.9 and pose.gaze_x < -0.7 and pose.happy > 0.9
    assert pose.tilt == pose.lean == pose.lift == pose.gesture == 0
    second = companion.grab().toImage()
    assert first != second
    if kind != "layers":
        assert first.copy(0, 190, 224, 90) == second.copy(0, 190, 224, 90)
    companion.set_motion(True)
    clock += 0.25
    companion.set_pose("thinking", 0, "neutral", None)
    assert pose.think > 0.9 and pose.tilt != 0


@pytest.fixture
def doll(tmp_path):
    folder = tmp_path / "doll"
    folder.mkdir()
    # Independent colored shapes for the rear accessory, front torso and two eyes.
    atlas = QImage(360, 300, QImage.Format.Format_ARGB32)
    atlas.fill(Qt.GlobalColor.transparent)
    with QPainter(atlas) as painter:
        painter.fillRect(10, 30, 160, 160, QColor("#ffb537"))
        painter.fillRect(275, 15, 60, 260, QColor("#359e55"))
        painter.fillRect(210, 110, 68, 150, QColor("#0d5abe"))
        painter.fillRect(45, 60, 25, 23, QColor("#6901be"))
        painter.fillRect(50, 64, 5, 9, QColor("#f2e4fd"))
        painter.fillRect(112, 60, 25, 23, QColor("#69cebe"))
    assert atlas.save(str(folder / "picture.png"))
    manifest = {
        "format": "butler-doll-1",
        "name": "分层测试",
        "atlas": "picture.png",
        "head": [0, 0, 180, 210],
        "body": [190, 0, 170, 300],
        "stage": [110, 0, 240, 300],
        "chin": [90, 120],
        "neck": [235, 120],
        "head_scale": 1,
        "mouth": [93, 100],
        "mouth_width": 20,
        "front_head": [[10, 30], [170, 30], [170, 130], [10, 130]],
        "front_body": [[210, 110], [278, 110], [278, 260], [210, 260]],
        "left_iris": [40, 55, 35, 35],
        "right_iris": [107, 55, 35, 35],
        "left_lid": [[32, 45], [82, 45], [82, 96], [32, 96]],
        "right_lid": [[100, 45], [150, 45], [150, 96], [100, 96]],
        "left_tones": ["#ffb537", "#ffb537"],
        "right_tones": ["#ffb537", "#ffb537"],
    }
    path = folder / "model.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_doll_preserves_eye_art_accessories_and_layer_order(companion, doll):
    assert companion.load_model(doll) == "分层测试"
    model = read_model(doll)

    def render(pose):
        image = QImage(320, 400, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            model.draw(painter, pose)
        return image

    rest = render(Pose())
    assert rest.pixelColor(125, 101) == QColor("#6901be")
    assert rest.pixelColor(210, 101) == QColor("#69cebe")
    assert rest.pixelColor(260, 38) == QColor("#359e55")
    assert rest.pixelColor(170, 164) == QColor("#ffb537")
    assert rest.pixelColor(170, 202) == QColor("#0d5abe")
    assert rest.pixelColor(245, 202) == QColor("#ffb537")
    for pose in (
        Pose(blink=1),
        Pose(mouth=0.9),
        Pose(shy=0.6),
        Pose(gaze_x=1),
        Pose(happy=1),
        Pose(surprised=1, motion=False),
        Pose(nervous=1, motion=False),
    ):
        frame = render(pose)
        assert frame != rest
        assert frame.copy(0, 270, 320, 100) == rest.copy(0, 270, 320, 100)
    assert render(Pose(blink=1)).pixelColor(125, 101) != rest.pixelColor(125, 101)
    assert render(Pose(tilt=4, lean=3, motion=False)) == rest


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("front_head", [[0, 0], [2, 2], [4, 1]]),
        ("front_body", [[0, 0], [2, 2], [4, 1]]),
        ("left_iris", [0, 0, 300, 300]),
        ("left_lid", [[1, 1]]),
        ("right_lid", [[0, 0], [25, 20], [20, 50]]),
        ("right_tones", ["wrong", "color"]),
        ("stage", [0, 0, 10, 0]),
        ("mouth_width", 0),
    ],
)
def test_invalid_doll_anchors_and_masks_fail_closed(doll, field, invalid):
    data = json.loads(doll.read_text(encoding="utf-8"))
    data[field] = invalid
    doll.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        read_model(doll)
