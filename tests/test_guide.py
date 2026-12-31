"""Pure pixel geometry plus Qt offscreen markers with a fake Win32 provider."""

import os

import pytest
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtWidgets import QApplication

from butler import guide, guide_watch, windows

CARD = windows.Window(100, 12, "card.exe", "never printed")
FRAME = (50, 20, 530, 360)
TARGET = (100, 120, 200, 160)


def test_normalized_box_restores_physical_crop_and_negative_origin():
    frame = (-2048, -200, 1792, 1960)
    full = (0, 0, 3840, 2160)
    # Full card downscaled to 1600x900, then normalized by the model.
    assert guide.map_box(frame, full, [0, 0, 1000, 1000]) == frame
    assert guide.map_box(frame, full, [250, 500, 500, 750]) == (-128, 340, 832, 880)
    crop = (1750, 200, 2350, 600)
    assert guide.map_box(frame, crop, [100, 250, 850, 752.5]) == (-148, 40, 154, 340)


@pytest.mark.parametrize(
    "box",
    [
        None,
        {},
        "1234",
        (0, 0, 20),
        (0, 0, 1, 1, 1),
        (False, 0, 500, 500),
        (0, 0, 1, "99"),
        (0, 0, 1001, 2),
        (0, -1, 100, 10),
        (0, 0, float("nan"), 1),
        (0, 0, 1, float("inf")),
        (0, 0, 10, 10**999),
        (250, 0, 50, 5),
        (0, 0, 0, 200),
        (1, 1, 1.01, 8),
    ],
)
def test_invalid_or_subpixel_box_never_creates_a_marker(box):
    assert guide.map_box(FRAME, (0, 0, 480, 340), box) is None


@pytest.mark.parametrize("crop", [None, (0, 0, 481, 300), (0, -2, 100, 100), (0, 3.5, 100, 200)])
def test_crop_must_be_known_and_inside_the_authorized_window(crop):
    assert guide.map_box(FRAME, crop, [100, 100, 900, 900]) is None


def test_mixed_dpi_uses_monitor_local_coordinates_on_each_side_of_the_seam():
    left = QRect(-2560, -200, 2048, 1152)  # 125%
    right = QRect(0, 0, 1280, 720)  # 150%
    area = QRectF(-50, 120, 140, 60)
    first, origin = guide._tile(area, left, 1.25)
    assert first == QRect(-552, 56, 40, 48)
    assert origin.toTuple() == (-50, 120)
    second, origin = guide._tile(area, right, 1.5)
    assert second == QRect(0, 80, 60, 40)
    assert origin.toTuple() == (0, 120)
    assert guide._tile(QRectF(5, 40, 40, 5), left, 1.25) is None


class FakeDesktop:
    dpi = 120
    key = 0
    hit = CARD.hwnd
    bounds = FRAME
    hook = 99
    callback = None

    def GetAsyncKeyState(self, key):
        assert key == 0x1B
        return self.key

    def GetDpiForWindow(self, hwnd):
        assert hwnd == CARD.hwnd
        return self.dpi

    def WindowFromPhysicalPoint(self, point):
        return self.hit

    def GetAncestor(self, hwnd, level):
        return CARD.hwnd if hwnd == 101 else hwnd

    def SetWinEventHook(self, start, end, module, callback, pid, tid, flags):
        assert pid == CARD.pid and tid == 0 and module is None and flags == 2
        self.callback = callback
        return self.hook

    def UnhookWinEvent(self, hook):
        assert self.hook == hook
        self.callback = None

    def event(self, event, hwnd=100, obj=0):
        self.callback(self.hook, event, hwnd, obj, 0, 0, 0)


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def layer(monkeypatch, app):
    desktop = FakeDesktop()
    monkeypatch.setattr(guide_watch, "_user", desktop, raising=False)
    monkeypatch.setattr(windows, "valid", lambda w: w is CARD)
    monkeypatch.setattr(windows, "frame_bounds", lambda w: desktop.bounds, raising=False)
    overlay = guide.GuideOverlay()
    if os.name != "nt":
        overlay._watch._callback = overlay._watch._event
    events = []
    overlay.target_changed.connect(events.append)
    yield overlay, desktop, events
    overlay.clear()
    overlay.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("style", ["circle", "arrow", "highlight"])
def test_visible_transparent_and_input_pass_through(layer, style, app):
    overlay, desktop, events = layer
    assert overlay.show_target(CARD, FRAME, TARGET, style)
    app.processEvents()
    assert events == [(150, 140)]
    (mark,) = overlay._marks.values()
    assert mark.isVisible()
    for flag in (
        Qt.WindowType.WindowStaysOnTopHint,
        Qt.WindowType.WindowDoesNotAcceptFocus,
        Qt.WindowType.WindowTransparentForInput,
        Qt.WindowType.FramelessWindowHint,
    ):
        assert mark.windowFlags() & flag
    assert mark.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    image = mark.grab().toImage()
    assert image.pixelColor(0, 0).alpha() == 0
    assert any(
        image.pixelColor(x, y).alpha() > 200
        for x in range(image.width())
        for y in range(image.height())
    )
    if style != "arrow":
        alpha = image.pixelColor(image.width() // 2, image.height() // 2).alpha()
        assert (0 < alpha < 128) if style == "highlight" else alpha == 0
    overlay.clear()
    overlay.clear()
    assert events[-1] is None and len(events) == 2
    assert desktop.callback is None and not mark.isVisible()


def test_follows_pure_move_and_withdraws_on_resize(layer):
    overlay, desktop, events = layer
    assert overlay.show_target(CARD, FRAME, TARGET, "circle")
    desktop.event(0x800B)
    desktop.event(0x8002, obj=-8)  # cursor
    desktop.event(0x8004, hwnd=200)  # unrelated window
    desktop.key = 1  # low bit from previous Esc
    desktop.bounds = (0, 80, 480, 420)
    assert overlay._update()
    assert events[-1] == (100, 200)
    desktop.bounds = (0, 80, 485, 420)
    assert not overlay._update()
    assert events == [(150, 140), (100, 200), None]


@pytest.mark.parametrize("event", [0x12, 0x13, 0x8015, 0x800B, 0x8004, 0x800C, 0x800E])
def test_accessibility_scroll_or_layout_invalidates_child_target(layer, event):
    overlay, desktop, events = layer
    assert overlay.show_target(CARD, FRAME, TARGET, "highlight")
    desktop.event(event, hwnd=101)
    assert not overlay._update()
    assert events[-1] is None and desktop.callback is None


@pytest.mark.parametrize(
    "attr,value", [("hit", 0), ("hit", 200), ("key", -32768), ("dpi", 144), ("bounds", None)]
)
def test_occlusion_escape_dpi_or_identity_change_clears(layer, attr, value):
    overlay, desktop, events = layer
    assert overlay.show_target(CARD, FRAME, TARGET, "arrow")
    setattr(desktop, attr, value)
    assert not overlay._update()
    assert not overlay._marks and events[-1] is None


def test_replacement_never_leaves_an_invalid_old_target(layer):
    overlay, desktop, events = layer
    assert overlay.show_target(CARD, FRAME, TARGET, "highlight")
    assert not overlay.show_target(CARD, FRAME, (40, 10, 60, 50), "circle")
    assert events[-1] is None
    assert not overlay.show_target(CARD, FRAME, TARGET, "bad")
    desktop.hit = 200
    assert not overlay.show_target(CARD, FRAME, TARGET, "circle")
    desktop.hit = 100
    desktop.hook = 0
    assert not overlay.show_target(CARD, FRAME, TARGET, "arrow")
    assert not overlay._marks


def test_fade_then_expiry_clears_gaze_and_releases_hook(layer, monkeypatch):
    overlay, desktop, events = layer
    now = 0
    monkeypatch.setattr(guide, "monotonic", lambda: now)
    assert overlay.show_target(CARD, FRAME, TARGET, "highlight")
    now = guide._LIFETIME - guide._FADE / 2
    assert overlay._update()
    (mark,) = overlay._marks.values()
    assert mark.alpha == pytest.approx(0.5)
    now = guide._LIFETIME
    assert not overlay._update()
    assert not mark.isVisible()
    assert events[-1] is None and desktop.callback is None
