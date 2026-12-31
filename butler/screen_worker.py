"""One short-lived Windows read. Only the parent owns the network connection."""

import json
import os
import sys
from dataclasses import asdict
from time import perf_counter

from . import windows
from .window_capture import WindowImage, capture_jpeg


def _elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)


async def observe(
    window: windows.Window,
    name: str,
    label: str = "",
    *,
    timings_ms: dict[str, float] | None = None,
) -> dict | WindowImage:
    # The worker never needs asyncio, dotenv, or a second event loop.
    import asyncio
    import subprocess
    from contextlib import suppress

    from .settings import ROOT

    # UIA providers can hang inside COM. A cancelled thread would keep reading
    # after revocation and could hold asyncio.run() open during shutdown.
    # Match multiprocessing.popen_spawn_win32. Terminating a venv launcher
    # alone can leave the interpreter which is actually reading the window.
    env = os.environ.copy()
    env.pop("GOOGLE_API_KEY", None)
    env.pop("GEMINI_API_KEY", None)
    if sys.prefix != sys.base_prefix:
        env["__PYVENV_LAUNCHER__"] = sys.executable
    start = perf_counter()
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
        request = {"window": asdict(window), "name": name, "label": label, "start": start}
        output, _ = await process.communicate(json.dumps(request).encode())
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode or not output:
        return {"status": "unavailable"}
    total = _elapsed(start)
    try:
        head, _, jpeg = output.partition(b"\n")
        meta = json.loads(head)
        phases = meta["timings_ms"]
        phases["transfer_exit"] = round(max(0.0, total - sum(phases.values())), 2)
        phases["total"] = total
        if timings_ms is not None:
            timings_ms.update(phases)
        if "result" in meta and not jpeg:
            result = meta["result"]
            if "bounds" in result:
                result["bounds"] = tuple(result["bounds"])
            return result
        image = WindowImage(
            jpeg, tuple(meta["bounds"]), tuple(meta["crop"]), tuple(meta["encoded_size"])
        )
        if windows.frame_bounds(window) != image.bounds:
            return {"status": "window_changed"}
        image.timings_ms.update(phases)
        return image
    except (KeyError, ValueError, TypeError):
        return {"status": "unavailable"}


def _read(
    window: windows.Window,
    name: str,
    label: str = "",
    timings_ms: dict[str, float] | None = None,
) -> dict | WindowImage:
    phases = timings_ms if timings_ms is not None else {}
    start = perf_counter()
    if not windows.valid(window):
        return {"status": "window_closed"}
    if name in ("look_at_screen", "zoom_pointer"):
        pointer = None
        if name == "zoom_pointer":
            pointer = windows.pointer_position(window)
            if pointer is None:
                return {"status": "outside_window"}
        if not windows.safe_for_capture(window):
            return {"status": "unsafe_or_unavailable"}
        frame = windows.frame_bounds(window)
        if not frame:
            return {"status": "window_changed"}
        if pointer is not None and windows.pointer_position(window) != pointer:
            return {"status": "pointer_moved"}
        phases["precheck"] = _elapsed(start)
        result = capture_jpeg(window.hwnd, frame, pointer)
        phases.update(result.timings_ms)
        start = perf_counter()
        if not windows.safe_for_capture(window):
            return {"status": "unsafe_or_unavailable"}
        if windows.frame_bounds(window) != frame:
            return {"status": "window_changed"}
        if pointer is not None and windows.pointer_position(window) != pointer:
            return {"status": "pointer_moved"}
        phases["postcheck"] = _elapsed(start)
    elif name in ("inspect_pointer", "get_selection", "read_page", "locate_control"):
        result = windows.read(window, name, label)
        phases["read"] = _elapsed(start)
    else:
        return {"status": "unsupported"}
    return result if windows.valid(window) else {"status": "window_closed"}


def _main():
    request = json.load(sys.stdin.buffer)
    phases = {"startup": _elapsed(request["start"])}
    try:
        windows.prepare_reader()
        result = _read(
            windows.Window(**request["window"]), request["name"], request["label"], phases
        )
    except Exception:
        result = {"status": "unavailable"}
    if isinstance(result, WindowImage):
        header = {"bounds": result.bounds, "crop": result.crop, "encoded_size": result.encoded_size}
    else:
        header = {"result": result}
    header["timings_ms"] = phases
    sys.stdout.buffer.write(json.dumps(header).encode() + b"\n")
    if isinstance(result, WindowImage):
        sys.stdout.buffer.write(result)


if __name__ == "__main__":
    _main()
