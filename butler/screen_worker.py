"""One short-lived Windows read. Only the parent owns the network connection."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import suppress
from dataclasses import asdict

from . import windows
from .settings import ROOT


async def observe(window: windows.Window, name: str) -> dict | bytes:
    # UIA providers can hang inside COM. A cancelled thread would keep reading
    # after revocation and could hold asyncio.run() open during shutdown.
    # Match multiprocessing.popen_spawn_win32. Terminating a venv launcher
    # alone can leave the interpreter which is actually reading the window.
    env = os.environ.copy()
    env.pop("GOOGLE_API_KEY", None)
    env.pop("GEMINI_API_KEY", None)
    if sys.prefix != sys.base_prefix:
        env["__PYVENV_LAUNCHER__"] = sys.executable
    process = await asyncio.create_subprocess_exec(
        sys._base_executable,
        "-m",
        "butler.screen_worker",
        cwd=ROOT,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        request = {"window": asdict(window), "name": name}
        output, _ = await process.communicate(json.dumps(request).encode())
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode or not output:
        return {"status": "unavailable"}
    if output.startswith(b"\xff\xd8") and output.endswith(b"\xff\xd9"):
        return output
    return json.loads(output)


def _read(window: windows.Window, name: str) -> dict | bytes:
    if not windows.valid(window):
        return {"status": "window_closed"}
    if name == "look_at_screen":
        from .window_capture import capture_jpeg

        if not windows.safe_for_capture(window):
            return {"status": "unsafe_or_unavailable"}
        result = capture_jpeg(window.hwnd)
        if not windows.safe_for_capture(window):
            return {"status": "unsafe_or_unavailable"}
    elif name in ("inspect_pointer", "get_selection", "read_page"):
        result = windows.read(window, name)
    else:
        return {"status": "unsupported"}
    return result if windows.valid(window) else {"status": "window_closed"}


if __name__ == "__main__":
    request = json.load(sys.stdin.buffer)
    result = _read(windows.Window(**request["window"]), request["name"])
    sys.stdout.buffer.write(result if isinstance(result, bytes) else json.dumps(result).encode())
