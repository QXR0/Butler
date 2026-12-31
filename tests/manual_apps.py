"""Opt-in UIA checks. Leave focus on the synthetic editor until its selection is read."""

import asyncio
import ctypes
import os
import secrets
import subprocess
from contextlib import asynccontextmanager
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from butler import windows
from butler.screen_worker import observe
from tests.live_cards import card


def _find_browser():
    for app in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for base in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            if root := os.getenv(base):
                path = Path(root) / app
                if path.is_file():
                    return path
    pytest.skip("Chrome or Edge required")


def _owned_page(pid: int, marker: str) -> windows.Window | None:
    """Never read another process's caption, even transiently."""
    owned = []

    @windows._enum
    def collect(hwnd, _):
        owner = wintypes.DWORD()
        windows._user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            owned.append(hwnd)
        return True

    windows._user.EnumWindows(collect, 0)
    for hwnd in owned:
        identity = windows._identity(hwnd)
        if not identity or identity[0] != pid:
            continue
        _, tid, born, app = identity
        title = ctypes.create_unicode_buffer(256)
        windows._user.GetWindowTextW(hwnd, title, len(title))
        if marker in title.value:
            target = windows.Window(hwnd, pid, app, title.value, tid, born)
            if windows.valid(target):
                return target
    return None


@asynccontextmanager
async def _browser():
    exe = _find_browser()
    marker = "Butler-" + secrets.token_hex(8)
    with TemporaryDirectory(prefix="butler-uia-") as directory:
        root = Path(directory)
        page = root / "fixture.html"
        page.write_text(
            f"""<!doctype html>
            <meta charset="utf-8">
            <meta http-equiv="Content-Security-Policy" content="default-src 'none'">
            <title>{marker}</title>
            <h1>Butler sample 6183</h1>
            <button aria-label="Export sample">Export</button>
            <button aria-label="Duplicate">A</button>
            <button aria-label="Duplicate">B</button>""",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.pop("GOOGLE_API_KEY", None)
        env.pop("GEMINI_API_KEY", None)
        child = await asyncio.create_subprocess_exec(
            str(exe),
            f"--user-data-dir={root / 'profile'}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-sync",
            "--disable-component-update",
            "--disable-background-networking",
            "--disable-background-mode",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-features=CalculateNativeWinOcclusion",
            "--host-resolver-rules=MAP * ~NOTFOUND",
            "--force-renderer-accessibility=complete",
            "--window-size=600,400",
            f"--app={page.as_uri()}",
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(12):
                while child.returncode is None:
                    if target := _owned_page(child.pid, marker):
                        break
                    await asyncio.sleep(0.1)
                else:
                    pytest.fail("Could not verify a separate browser process")
            # Expose only this dedicated fixture. A background browser can omit
            # its document or put the target behind another application.
            assert _owned_page(child.pid, marker) == target
            user = ctypes.WinDLL("user32")
            user.SetWindowPos.argtypes = (
                wintypes.HWND,
                wintypes.HWND,
                *([ctypes.c_int] * 4),
                wintypes.UINT,
            )
            assert user.SetWindowPos(
                target.hwnd, -1, 0, 0, 0, 0, 0x13
            )  # no activation, move or resize
            await asyncio.sleep(1.2)
            assert _owned_page(child.pid, marker) == target
            yield target
        finally:
            if child.returncode is None:
                child.terminate()
            await child.wait()
            await asyncio.sleep(0.7)


async def test_editor_reads_only_selected_number():
    async with card("selection", "2789") as editor:
        async with asyncio.timeout(6):
            focused = windows._user.GetForegroundWindow() == editor.window.hwnd
            print("Synthetic editor foreground", focused)
            selected = await observe(editor.window, "get_selection")
            if not focused and windows._user.GetForegroundWindow() != editor.window.hwnd:
                assert selected == {"status": "outside_window"}
                pytest.skip(
                    "Verified rejection. Windows did not grant the editor foreground focus."
                )
            assert selected == {"status": "ok", "text": "2789", "truncated": False}
    assert not windows.valid(editor.window)


async def test_browser_page_and_control_scope():
    async with _browser() as target:
        print("Synthetic browser UIA", target.app)
        async with asyncio.timeout(15):
            page = await observe(target, "read_page")
            assert page["status"] == "ok", page["status"]
            assert "6183" in page["text"]
            match = await observe(target, "locate_control", "Export sample")
            assert match["status"] == "ok", match["status"]
            duplicate = await observe(target, "locate_control", "Duplicate")
            assert duplicate["status"] == "ambiguous", duplicate["status"]
    assert not windows.valid(target)
