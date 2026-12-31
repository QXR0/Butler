"""Short-lived, process-scoped Windows invalidation for a visible guide."""

import ctypes as c
import os
from ctypes import wintypes as w

from . import windows

if os.name == "nt":
    _user = c.WinDLL("user32")
    _user.GetDpiForWindow.argtypes = (w.HWND,)
    _user.GetAsyncKeyState.restype = w.SHORT
    _user.GetAncestor.argtypes = (w.HWND, w.UINT)
    _user.GetAncestor.restype = w.HWND
    _user.WindowFromPhysicalPoint.argtypes = (w.POINT,)
    _user.WindowFromPhysicalPoint.restype = w.HWND
    _callback = c.WINFUNCTYPE(None, w.HANDLE, w.DWORD, w.HWND, w.LONG, w.LONG, w.DWORD, w.DWORD)
    _user.SetWinEventHook.argtypes = (
        w.DWORD,
        w.DWORD,
        w.HMODULE,
        _callback,
        w.DWORD,
        w.DWORD,
        w.DWORD,
    )
    _user.SetWinEventHook.restype = w.HANDLE
    _user.UnhookWinEvent.argtypes = (w.HANDLE,)


def _root(hwnd):
    return hwnd and _user.GetAncestor(hwnd, 2)  # GA_ROOT


def _exposed(hwnd, rect):
    # Reject occlusion at the centre and edges. The layered, input-transparent
    # marking itself must leave all these hit tests unchanged.
    left, top, right, bottom = rect
    return all(
        _root(_user.WindowFromPhysicalPoint(w.POINT(x, y))) == hwnd
        for x in (left, (left + right) // 2, right - 1)
        for y in (top, (top + bottom) // 2, bottom - 1)
    )


class Watch:
    def __init__(self):
        self._handle = None
        self._changed = False
        if os.name == "nt":
            self._callback = _callback(self._event)

    def start(self, window: windows.Window) -> bool:
        if not window.pid or not windows.valid(window):
            return False
        self._window = window
        self._dpi = _user.GetDpiForWindow(window.hwnd)
        self._changed = False
        # Out-of-context notifications on this Qt thread. Skip Butler itself.
        # The callback only checks object IDs, never reads text or screen pixels.
        self._handle = _user.SetWinEventHook(0x12, 0x8020, None, self._callback, window.pid, 0, 2)
        return bool(self._handle and self._dpi)

    def _event(self, hook, event, hwnd, obj, child, thread, timestamp):
        if hook != self._handle or self._changed or obj in (-7, -8):  # caret, cursor
            return
        if event == 0x800B:  # LOCATIONCHANGE on the root may be a simple move
            if hwnd == self._window.hwnd and obj == child == 0:
                return
        elif event not in (
            0x12,
            0x13,
            0x8015,  # scroll start, end, content scrolled
            0x8000,
            0x8001,
            0x8002,
            0x8003,
            0x8004,  # create, destroy, show, hide, reorder
            0x8006,
            0x800C,
            0x800E,
            0x800F,
            0x8020,  # selection, name, value, parent, children
        ):
            return
        if hwnd == self._window.hwnd or _root(hwnd) == self._window.hwnd:
            self._changed = True

    def bounds(self):
        window = self._window
        if (
            self._changed
            or _user.GetAsyncKeyState(0x1B) < 0  # Esc, without intercepting it
            or _user.GetDpiForWindow(window.hwnd) != self._dpi
        ):
            return None
        return windows.frame_bounds(window)

    def visible(self, rect):
        return _exposed(self._window.hwnd, rect) and not self._changed

    def close(self):
        if self._handle:
            _user.UnhookWinEvent(self._handle)
            self._handle = None
        self._window = None
