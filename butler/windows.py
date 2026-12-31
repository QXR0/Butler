"""Local window picker and read-only UI Automation in a disposable MTA worker."""

import ctypes as c
import os
import sys
from ctypes import byref, sizeof
from ctypes import wintypes as w
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    app: str
    title: str = field(repr=False)
    tid: int = 0
    created: int = 0


type Bounds = tuple[int, int, int, int]


# No desktop queries or COM initialisation on import. Use private DLL wrappers so
# that another component changing ctypes signatures cannot truncate a handle.
if os.name == "nt":
    _user = c.WinDLL("user32")
    _user.SetThreadDpiAwarenessContext.argtypes = (w.HANDLE,)
    _user.SetThreadDpiAwarenessContext.restype = w.HANDLE
    _kernel = c.WinDLL("kernel32")
    _dwm = c.WinDLL("dwmapi")
    _enum = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    _user.EnumWindows.argtypes = (_enum, w.LPARAM)
    _user.GetThreadDesktop.restype = w.HDESK
    _user.GetUserObjectInformationW.argtypes = (w.HANDLE, c.c_int, w.LPVOID, w.DWORD, w.LPDWORD)
    _user.GetAncestor.argtypes = (w.HWND, w.UINT)
    _user.GetAncestor.restype = w.HWND
    _user.GetForegroundWindow.restype = _user.GetShellWindow.restype = w.HWND
    _user.WindowFromPhysicalPoint.argtypes = (w.POINT,)
    _user.WindowFromPhysicalPoint.restype = w.HWND
    _user.GetWindowThreadProcessId.argtypes = (w.HWND, w.LPDWORD)
    _user.GetWindowThreadProcessId.restype = w.DWORD
    _user.GetWindowDisplayAffinity.argtypes = (w.HWND, w.LPDWORD)
    _user.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, c.c_int)
    _user.IsWindowVisible.argtypes = _user.IsIconic.argtypes = (w.HWND,)
    _dwm.DwmGetWindowAttribute.argtypes = (w.HWND, w.DWORD, w.LPVOID, w.DWORD)
    _kernel.OpenProcess.restype = w.HANDLE
    _kernel.CloseHandle.argtypes = (w.HANDLE,)
    _kernel.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, w.LPDWORD)
    _kernel.GetProcessTimes.argtypes = (w.HANDLE,) + (c.POINTER(w.FILETIME),) * 4


def _unlocked() -> bool:
    if os.name != "nt":
        return False
    desktop = _user.GetThreadDesktop(_kernel.GetCurrentThreadId())
    active = w.BOOL()
    # UOI_IO is false when the input desktop has switched to Winlogon or UAC.
    return bool(
        desktop
        and _user.GetUserObjectInformationW(desktop, 6, byref(active), sizeof(active), None)
        and active.value
    )


def prepare_reader() -> None:
    """One-shot child thread only. Keep the GUI process's DPI context untouched."""
    # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    if not _user.SetThreadDpiAwarenessContext(-4):
        raise OSError("DPI awareness unavailable")


def _identity(hwnd: int):
    pid, cloaked, affinity = w.DWORD(), w.DWORD(), w.DWORD()
    tid = _user.GetWindowThreadProcessId(hwnd, byref(pid))
    if (
        not tid
        or pid.value == os.getpid()
        or _user.GetShellWindow() == hwnd
        or _user.GetAncestor(hwnd, 2) != hwnd  # GA_ROOT
        or not _user.IsWindowVisible(hwnd)
        or _user.IsIconic(hwnd)
        or _dwm.DwmGetWindowAttribute(hwnd, 14, byref(cloaked), sizeof(cloaked))  # DWMWA_CLOAKED
        or cloaked.value
        or (_user.GetWindowDisplayAffinity(hwnd, byref(affinity)) and affinity.value)
    ):
        return None
    process = _kernel.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    try:
        path = c.create_unicode_buffer(1024)
        length = w.DWORD(len(path))
        created, end, kernel, user = (w.FILETIME() for _ in range(4))
        if not _kernel.QueryFullProcessImageNameW(process, 0, path, byref(length)):
            return None
        app = os.path.basename(path.value)
        if not app or app.lower() in {
            "consent.exe",
            "credentialuibroker.exe",
            "lockapp.exe",
            "logonui.exe",
            "1password.exe",
            "bitwarden.exe",
            "keepass.exe",
            "keepassxc.exe",
        }:
            return None
        if not _kernel.GetProcessTimes(
            process, byref(created), byref(end), byref(kernel), byref(user)
        ):
            return None
        return pid.value, tid, (created.dwHighDateTime << 32) | created.dwLowDateTime, app
    finally:
        _kernel.CloseHandle(process)


def valid(window: Window) -> bool:
    """Check ownership without reading window text, UIA properties or pixels."""
    try:
        expected = window.pid, window.tid, window.created, window.app
        return _unlocked() and _identity(window.hwnd) == expected
    except (OSError, ValueError, OverflowError, c.ArgumentError):
        return False


def frame_bounds(window: Window) -> Bounds | None:
    """Physical pixels, right and bottom exclusive, without invisible resize borders."""
    rect = w.RECT()
    if (
        valid(window)
        and not _dwm.DwmGetWindowAttribute(window.hwnd, 9, byref(rect), sizeof(rect))
        and rect.left < rect.right
        and rect.top < rect.bottom
    ):
        return rect.left, rect.top, rect.right, rect.bottom
    return None


def list_windows() -> list[Window]:
    """Only called on explicit picker requests. Captions stay local."""
    if not _unlocked():
        return []
    handles = []

    @_enum
    def collect(hwnd, _):
        handles.append(hwnd)
        return True

    if not _user.EnumWindows(collect, 0):
        return []
    windows = []
    for hwnd in handles:
        identity = _identity(hwnd)
        if not identity:
            continue
        pid, tid, created, app = identity
        caption = c.create_unicode_buffer(256)
        if _user.GetWindowTextW(hwnd, caption, len(caption)):
            window = Window(hwnd, pid, app, caption.value, tid, created)
            if valid(window):
                windows.append(window)
    return windows


class _Refused(Exception):
    pass


def _check(condition, reason="unavailable"):
    if not condition:
        raise _Refused(reason)


def _read_ranges(ranges, limit: int, empty: str) -> dict:
    _check(ranges, empty)
    text = ""
    count = ranges.Length
    for i in range(min(count, 32)):
        part = ranges.GetElement(i).GetText(limit + 1 - len(text))
        if part:
            text += ("\n" if text else "") + part
            if len(text) > limit:
                break
    _check(text, empty)
    return {"status": "ok", "text": text[:limit], "truncated": len(text) > limit or count > 32}


def _check_hit(hwnd, point, *, guide=False):
    hit = _user.WindowFromPhysicalPoint(point)
    root = hit and _user.GetAncestor(hit, 2)
    if guide and root and root != hwnd:
        # The renderer can move its own pet, then rechecks all nine hit points
        # before acknowledging the mark. Never use this exception for reads.
        owner = w.DWORD()
        _user.GetWindowThreadProcessId(root, byref(owner))
        if owner.value and owner.value == os.getppid():
            return
    _check(root == hwnd, "outside_window")


def _pointer(hwnd):
    point = w.POINT()
    _check(_user.GetPhysicalCursorPos(byref(point)))
    _check_hit(hwnd, point)
    return point


def pointer_position(window: Window) -> tuple[int, int] | None:
    try:
        if valid(window):
            point = _pointer(window.hwnd)
            return point.x, point.y
    except (_Refused, OSError):
        pass
    return None


def _automation():
    # comtypes initializes COM on first import and uninitializes on exit.
    # Only the dedicated worker's main thread imports it.
    sys.coinit_flags = 0  # COINIT_MULTITHREADED
    from comtypes import client

    ui = client.GetModule("UIAutomationCore.dll")
    return ui, client.CreateObject(ui.CUIAutomation, interface=ui.IUIAutomation)


class _Reader:
    def __init__(self, window: Window):
        self.window = window
        self.ui, self.auto = _automation()
        self.root = self.auto.ElementFromHandle(window.hwnd)
        _check(self.root and self.root.CurrentNativeWindowHandle == window.hwnd)
        _check(self.root.CurrentProcessId == window.pid)
        _check(not self.root.CurrentIsPassword, "sensitive")

    def _inside(self, element):
        """Prove ancestry before reading names or patterns, including virtual controls."""
        walker = self.auto.RawViewWalker
        for _ in range(64):
            _check(element and element.CurrentProcessId == self.window.pid, "outside_window")
            hwnd = element.CurrentNativeWindowHandle
            _check(not hwnd or _user.GetAncestor(hwnd, 2) == self.window.hwnd, "outside_window")
            _check(not element.CurrentIsPassword, "sensitive")
            if element.CurrentControlType == self.ui.UIA_EditControlTypeId:
                password = element.GetCurrentPropertyValueEx(self.ui.UIA_IsPasswordPropertyId, True)
                _check(password is False, "sensitive")
            if self.auto.CompareElements(element, self.root):
                return
            _check(
                element.CurrentControlType != self.ui.UIA_TitleBarControlTypeId, "outside_window"
            )
            element = walker.GetParentElement(element)
        raise _Refused("outside_window")

    def _visible(self, condition):
        return self.auto.CreateAndCondition(
            condition, self.auto.CreatePropertyCondition(self.ui.UIA_IsOffscreenPropertyId, False)
        )

    def _check_passwords(self, element):
        protected = self.auto.CreatePropertyCondition(self.ui.UIA_IsPasswordPropertyId, True)
        _check(not element.FindFirst(self.ui.TreeScope_Subtree, protected), "sensitive")

    def _check_inputs(self):
        condition = self.auto.CreatePropertyCondition
        ui = self.ui
        self._check_passwords(self.root)
        edits = self.root.FindAll(
            ui.TreeScope_Descendants,
            condition(ui.UIA_ControlTypePropertyId, ui.UIA_EditControlTypeId),
        )
        _check(edits and edits.Length <= 64)
        for i in range(edits.Length):
            self._inside(edits.GetElement(i))

    def check_page(self):
        """Require a verified content element before capturing any pixels."""
        self._check_inputs()
        condition = self.auto.CreatePropertyCondition
        ui = self.ui
        # The system menu in a standard title bar can itself report content.
        content = self.auto.CreateAndCondition(
            condition(ui.UIA_IsContentElementPropertyId, True),
            self.auto.CreateNotCondition(
                condition(ui.UIA_ControlTypePropertyId, ui.UIA_MenuItemControlTypeId)
            ),
        )
        first = self.root.FindFirst(ui.TreeScope_Descendants, self._visible(content))
        _check(first, "no_text")
        self._inside(first)

    def inspect_pointer(self):
        point = _pointer(self.window.hwnd)
        element = self.auto.ElementFromPoint(point)
        self._inside(element)
        _check(not self.auto.CompareElements(element, self.root))
        _check(not element.CurrentIsOffscreen)
        label = (element.CurrentName or "").strip()
        _check(label and label != self.window.title, "no_text")
        info = {
            "status": "ok",
            "name": label[:160],
            "role": (element.CurrentLocalizedControlType or "")[:48],
            "enabled": bool(element.CurrentIsEnabled),
        }
        self._inside(element)
        current = self.auto.ElementFromPoint(_pointer(self.window.hwnd))
        _check(self.auto.CompareElements(element, current), "pointer_moved")
        return info

    def locate_control(self, label: str) -> dict:
        frame = frame_bounds(self.window)
        _check(frame)
        self._check_passwords(self.root)
        named = self.auto.CreatePropertyCondition(self.ui.UIA_NamePropertyId, label)
        matches = self.root.FindAll(self.ui.TreeScope_Descendants, self._visible(named))
        _check(matches and matches.Length, "not_found")
        _check(matches.Length == 1, "ambiguous")
        element = matches.GetElement(0)
        self._inside(element)
        _check(not element.CurrentIsOffscreen and element.CurrentName == label, "not_found")
        rect = element.CurrentBoundingRectangle
        left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
        _check(
            frame[0] <= left < right <= frame[2] and frame[1] <= top < bottom <= frame[3],
            "outside_window",
        )
        _check_hit(self.window.hwnd, w.POINT((left + right) // 2, (top + bottom) // 2), guide=True)
        self._inside(element)
        _check(frame_bounds(self.window) == frame, "window_changed")
        return {"status": "ok", "bounds": (left, top, right, bottom)}

    def _pattern(self, element):
        pattern = element.GetCurrentPattern(self.ui.UIA_TextPatternId)
        _check(pattern)
        return pattern.QueryInterface(self.ui.IUIAutomationTextPattern)

    def get_selection(self):
        _check(_user.GetForegroundWindow() == self.window.hwnd, "outside_window")
        element = self.auto.GetFocusedElement()
        self._inside(element)
        _check(not element.CurrentIsOffscreen)
        self._check_passwords(element)
        result = _read_ranges(self._pattern(element).GetSelection(), 1024, "no_selection")
        self._inside(element)
        self._check_passwords(element)
        _check(self.auto.CompareElements(element, self.auto.GetFocusedElement()), "outside_window")
        _check(_user.GetForegroundWindow() == self.window.hwnd, "outside_window")
        return result

    def read_page(self):
        # Some browsers expose a foreign system pane before their document.
        # Verify the actual text provider, not an unrelated first content item.
        self._check_inputs()
        ui = self.ui
        condition = self.auto.CreatePropertyCondition
        for role in (ui.UIA_DocumentControlTypeId, ui.UIA_EditControlTypeId):
            target = self.auto.CreateAndCondition(
                condition(ui.UIA_ControlTypePropertyId, role),
                condition(ui.UIA_IsTextPatternAvailablePropertyId, True),
            )
            if role == ui.UIA_DocumentControlTypeId:
                element = self.root.FindFirst(ui.TreeScope_Descendants, self._visible(target))
                if not element:
                    continue
            else:
                # Avoid mistaking browser search/address fields for the page.
                edits = self.root.FindAll(ui.TreeScope_Descendants, self._visible(target))
                _check(edits and edits.Length == 1, "no_text")
                element = edits.GetElement(0)
            self._inside(element)
            result = _read_ranges(self._pattern(element).GetVisibleRanges(), 2048, "no_text")
            self._inside(element)
            self._check_passwords(self.root)
            if role == ui.UIA_EditControlTypeId:
                _check(len(result["text"].strip().splitlines()) > 1, "no_text")
                result["scope"] = "edit"
            else:
                result["scope"] = "document"
            return result


def read(window: Window, name: str, label: str = "") -> dict:
    try:
        _check(valid(window))
        if name == "locate_control":
            _check(
                isinstance(label, str)
                and 0 < len(label) <= 160
                and label.strip()
                and label.isprintable(),
                "invalid_request",
            )
            result = _Reader(window).locate_control(label)
        else:
            _check(name in ("inspect_pointer", "get_selection", "read_page"))
            result = getattr(_Reader(window), name)()
        _check(valid(window))
        return result
    except _Refused as refused:
        return {"status": str(refused)}
    except Exception:
        # Providers can fail or disappear. Never forward raw COM errors.
        return {"status": "unavailable"}


def safe_for_capture(window: Window) -> bool:
    try:
        _check(valid(window))
        _Reader(window).check_page()
        return valid(window)
    except Exception:
        return False
