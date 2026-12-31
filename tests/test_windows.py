"""No desktop access. Model UIA elements, providers and hit testing in memory."""

from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from butler import windows as win

WINDOW = win.Window(11, 22, "example.exe", "local caption", 33, 44)
IDENTITY = (22, 33, 44, "example.exe")


def array(*items):
    return NS(Length=len(items), GetElement=items.__getitem__)


def ranges(text):
    return array(NS(GetText=lambda size: text[:size]))


def test_picker_rechecks_identity_and_retains_captions_locally(monkeypatch):
    def caption(hwnd, buf, size):
        buf.value = WINDOW.title
        return len(buf.value)

    user = NS(EnumWindows=lambda fn, _: fn(11, 0) and fn(12, 0), GetWindowTextW=caption)
    monkeypatch.setattr(win, "_enum", lambda fn: fn, raising=False)
    monkeypatch.setattr(win, "_user", user, raising=False)
    monkeypatch.setattr(win, "_unlocked", lambda: True)
    identity = Mock(
        side_effect=[IDENTITY, IDENTITY, IDENTITY, None, (22, 33, 55, "example.exe"), OSError()]
    )
    monkeypatch.setattr(win, "_identity", identity)
    assert win.list_windows() == [WINDOW]
    assert WINDOW.title not in repr(WINDOW)
    assert not win.valid(WINDOW)  # Reused PID with different creation time.
    assert not win.valid(WINDOW)  # Native API failure.


def test_locked_desktop_does_not_enumerate_or_read(monkeypatch):
    monkeypatch.setattr(win, "_unlocked", lambda: False)
    automation = Mock()
    monkeypatch.setattr(win, "_automation", automation)
    assert win.list_windows() == []
    assert not win.valid(WINDOW)
    assert not win.safe_for_capture(WINDOW)
    assert win.read(WINDOW, "inspect_pointer") == {"status": "unavailable"}
    automation.assert_not_called()


@pytest.fixture
def desktop(monkeypatch):
    ui = NS(
        UIA_EditControlTypeId=1,
        UIA_TitleBarControlTypeId=2,
        UIA_DocumentControlTypeId=3,
        UIA_IsPasswordPropertyId=4,
        UIA_TextPatternId=5,
        IUIAutomationTextPattern=6,
        TreeScope_Subtree=7,
        TreeScope_Descendants=8,
        UIA_ControlTypePropertyId=9,
        UIA_IsContentElementPropertyId=10,
        UIA_MenuItemControlTypeId=11,
        UIA_IsOffscreenPropertyId=12,
        UIA_IsTextPatternAvailablePropertyId=13,
        UIA_NamePropertyId=14,
    )
    user = NS(
        GetPhysicalCursorPos=lambda p: True,
        GetWindowThreadProcessId=lambda hwnd, pid: 0,
        WindowFromPhysicalPoint=lambda p: WINDOW.hwnd,
        GetForegroundWindow=lambda: WINDOW.hwnd,
        GetAncestor=lambda hwnd, kind: hwnd,
    )
    root = NS(
        CurrentProcessId=22,
        CurrentNativeWindowHandle=11,
        CurrentIsPassword=False,
        CurrentControlType=0,
    )
    pattern = NS(GetSelection=lambda: ranges("a" * 2000), GetVisibleRanges=lambda: ranges("body"))
    child = NS(
        CurrentProcessId=22,
        CurrentNativeWindowHandle=None,
        CurrentIsPassword=False,
        CurrentControlType=1,
        CurrentName="播放",
        CurrentLocalizedControlType="按钮",
        CurrentIsEnabled=True,
        CurrentIsOffscreen=False,
        FindFirst=lambda *args: None,
        GetCurrentPropertyValueEx=lambda *_: False,
        GetCurrentPattern=Mock(return_value=NS(QueryInterface=lambda _: pattern)),
    )
    root.FindFirst = lambda scope, _: child if scope == ui.TreeScope_Descendants else None
    root.FindAll = lambda *_: array(child)
    auto = NS(
        ElementFromHandle=lambda hwnd: root,
        ElementFromPoint=Mock(return_value=child),
        GetFocusedElement=lambda: child,
        RawViewWalker=NS(GetParentElement=lambda _: root),
        CompareElements=lambda a, b: a is b,
        CreatePropertyCondition=lambda prop, val: (prop, val),
        CreateAndCondition=lambda a, b: (a, b),
        CreateNotCondition=lambda a: ("not", a),
    )
    monkeypatch.setattr(win, "_user", user, raising=False)
    monkeypatch.setattr(win, "_unlocked", lambda: True)
    monkeypatch.setattr(win, "_identity", lambda _: IDENTITY)
    monkeypatch.setattr(win, "_automation", lambda: (ui, auto))
    return NS(user=user, auto=auto, child=child, root=root, pattern=pattern)


@pytest.fixture
def control(desktop, monkeypatch):
    def frame(hwnd, attribute, output, size):
        assert hwnd == WINDOW.hwnd and attribute == 9
        output._obj.left = -1100
        output._obj.top = -500
        output._obj.right = -100
        output._obj.bottom = 150
        return 0

    monkeypatch.setattr(win, "_dwm", NS(DwmGetWindowAttribute=frame), raising=False)
    desktop.child.CurrentBoundingRectangle = NS(left=-1050, top=-300, right=-980, bottom=-245)
    return desktop


def test_frame_bounds_are_physical_and_rechecked(control, monkeypatch):
    assert win.frame_bounds(WINDOW) == (-1100, -500, -100, 150)
    monkeypatch.setattr(win, "_identity", lambda _: None)
    assert win.frame_bounds(WINDOW) is None
    assert win.pointer_position(WINDOW) is None


def test_worker_requires_per_monitor_awareness(monkeypatch):
    switch = Mock(side_effect=[1, None])
    monkeypatch.setattr(win, "_user", NS(SetThreadDpiAwarenessContext=switch), raising=False)
    win.prepare_reader()
    switch.assert_called_once_with(-4)
    with pytest.raises(OSError):
        win.prepare_reader()


def test_locate_control_uses_exact_visible_uia_name_and_physical_rect(control):
    control.root.FindAll = Mock(return_value=array(control.child))
    assert win.read(WINDOW, "locate_control", "播放") == {
        "status": "ok",
        "bounds": (-1050, -300, -980, -245),
    }
    control.root.FindAll.assert_called_once_with(8, ((14, "播放"), (12, False)))
    assert win.read(WINDOW, "locate_control", "播") == {"status": "not_found"}


@pytest.mark.parametrize("name", ["", " ", "\n播放", "A" * 161, 3])
def test_invalid_control_name_rejected_before_uia(control, name, monkeypatch):
    automation = Mock()
    monkeypatch.setattr(win, "_automation", automation)
    assert win.read(WINDOW, "locate_control", name) == {"status": "invalid_request"}
    automation.assert_not_called()


@pytest.mark.parametrize("count,status", [(0, "not_found"), (2, "ambiguous")])
def test_reject_missing_or_duplicate_controls(control, count, status):
    control.root.FindAll = lambda *_: array(*([control.child] * count))
    assert win.read(WINDOW, "locate_control", "播放") == {"status": status}


@pytest.mark.parametrize(
    "field,value,status",
    [
        ("CurrentProcessId", 15, "outside_window"),
        ("CurrentIsPassword", True, "sensitive"),
        ("CurrentIsOffscreen", True, "not_found"),
        ("CurrentBoundingRectangle", NS(left=-620, top=0, right=10, bottom=50), "outside_window"),
        ("CurrentBoundingRectangle", NS(left=-620, top=0, right=-620, bottom=50), "outside_window"),
    ],
)
def test_locate_rejects_unverifiable_target(control, field, value, status):
    setattr(control.child, field, value)
    assert win.read(WINDOW, "locate_control", "播放") == {"status": status}


def test_locate_blocks_occluded_control_and_moving_frame(control, monkeypatch):
    control.user.WindowFromPhysicalPoint = lambda _: 99
    assert win.read(WINDOW, "locate_control", "播放") == {"status": "outside_window"}
    assert win.pointer_position(WINDOW) is None
    control.user.WindowFromPhysicalPoint = lambda _: WINDOW.hwnd
    monkeypatch.setattr(win, "frame_bounds", Mock(side_effect=[win.frame_bounds(WINDOW), None]))
    assert win.read(WINDOW, "locate_control", "播放") == {"status": "window_changed"}


def test_pointer_only_returns_minimal_fields(desktop):
    assert win.read(WINDOW, "inspect_pointer") == {
        "status": "ok",
        "name": "播放",
        "role": "按钮",
        "enabled": True,
    }
    desktop.child.CurrentName = WINDOW.title
    assert win.read(WINDOW, "inspect_pointer") == {"status": "no_text"}


def test_pointer_moved_within_window_discards_control(desktop):
    desktop.auto.ElementFromPoint.side_effect = [desktop.child, object()]
    assert win.read(WINDOW, "inspect_pointer") == {"status": "pointer_moved"}


def test_occlusion_or_focus_change_blocks_out_of_scope_read(desktop):
    desktop.user.WindowFromPhysicalPoint = lambda _: 12
    desktop.user.GetForegroundWindow = lambda: 12
    assert win.read(WINDOW, "inspect_pointer") == {"status": "outside_window"}
    assert win.read(WINDOW, "get_selection") == {"status": "outside_window"}
    desktop.auto.ElementFromPoint.assert_not_called()
    desktop.child.GetCurrentPattern.assert_not_called()


@pytest.mark.parametrize(
    "field,value", [("CurrentNativeWindowHandle", 12), ("CurrentProcessId", 99)]
)
def test_uia_element_must_belong_to_shared_window(desktop, field, value):
    setattr(desktop.child, field, value)
    assert win.read(WINDOW, "inspect_pointer") == {"status": "outside_window"}
    assert not win.safe_for_capture(WINDOW)


@pytest.mark.parametrize("unknown", [True, False])
def test_sensitive_or_unknown_input_never_returns_content(desktop, unknown):
    desktop.child.CurrentIsPassword = not unknown
    desktop.child.GetCurrentPropertyValueEx = lambda *_: object()
    for name in ("inspect_pointer", "get_selection", "read_page"):
        assert win.read(WINDOW, name) == {"status": "sensitive"}
    assert not win.safe_for_capture(WINDOW)
    desktop.child.GetCurrentPattern.assert_not_called()


def test_selection_is_bounded_and_never_expands_empty_ranges(desktop):
    assert win.read(WINDOW, "get_selection") == {
        "status": "ok",
        "text": "a" * 1024,
        "truncated": True,
    }
    desktop.pattern.GetSelection = lambda: ranges("")
    assert win.read(WINDOW, "get_selection") == {"status": "no_selection"}


def test_visible_text_only_and_password_blocks_whole_window(desktop):
    assert win.safe_for_capture(WINDOW)
    assert win.read(WINDOW, "read_page") == {
        "status": "ok",
        "text": "body",
        "scope": "document",
        "truncated": False,
    }
    desktop.root.FindFirst = lambda *_: object()
    assert not win.safe_for_capture(WINDOW)
    assert win.read(WINDOW, "read_page") == {"status": "sensitive"}


def test_edit_fallback_rejects_address_bar(desktop):
    desktop.root.FindFirst = Mock(side_effect=[None, None, None] * 2)
    assert win.read(WINDOW, "read_page") == {"status": "no_text"}
    desktop.pattern.GetVisibleRanges = lambda: ranges("first\nsecond")
    assert win.read(WINDOW, "read_page")["scope"] == "edit"


def test_foreign_pane_is_never_a_text_provider_or_capture_witness(desktop):
    foreign = NS(CurrentProcessId=55)
    desktop.root.FindFirst = Mock(
        side_effect=[None, foreign, None, desktop.child, None, None, foreign]
    )
    assert not win.safe_for_capture(WINDOW)
    assert win.read(WINDOW, "read_page")["scope"] == "document"
    assert win.read(WINDOW, "read_page") == {"status": "outside_window"}


def test_provider_failure_and_window_closure_discard_text(desktop, monkeypatch):
    desktop.pattern.GetSelection = Mock(side_effect=OSError("private document"))
    assert win.read(WINDOW, "get_selection") == {"status": "unavailable"}
    monkeypatch.setattr(win, "_identity", Mock(side_effect=[IDENTITY, None]))
    assert win.read(WINDOW, "inspect_pointer") == {"status": "unavailable"}


def test_only_guidance_can_defer_parent_window_occlusion_to_qt(control, monkeypatch):
    monkeypatch.setattr(win.os, "getppid", lambda: 123)
    control.user.GetWindowThreadProcessId = lambda hwnd, pid: setattr(pid._obj, "value", 123)
    control.user.WindowFromPhysicalPoint = lambda _: 99
    assert win.read(WINDOW, "locate_control", "播放")["status"] == "ok"
    assert win.read(WINDOW, "inspect_pointer")["status"] == "outside_window"
    assert win.pointer_position(WINDOW) is None
