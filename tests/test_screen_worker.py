"""Offline safety checks. Do not call any real UI Automation or capture API."""

import asyncio
import json
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from butler import screen_worker, window_capture, windows

TARGET = windows.Window(101, 102, "example.exe", "local caption")
FRAME = (100, -400, 1100, 100)
JPEG = window_capture.WindowImage(b"\xff\xd8\xff\xd9", FRAME, (0, 0, 1000, 500), (1000, 500))


@pytest.fixture
def snapshot(monkeypatch):
    capture = Mock(return_value=JPEG)
    monkeypatch.setattr(screen_worker, "capture_jpeg", capture)
    monkeypatch.setattr(windows, "valid", lambda _: True)
    monkeypatch.setattr(windows, "frame_bounds", lambda _: FRAME)
    monkeypatch.setattr(windows, "safe_for_capture", lambda _: True)
    return capture


@pytest.mark.parametrize("before,after", [(False, False), (True, False), (True, True)])
def test_sensitive_before_or_after_capture_discards_image(monkeypatch, snapshot, before, after):
    monkeypatch.setattr(windows, "safe_for_capture", Mock(side_effect=[before, after]))
    result = screen_worker._read(TARGET, "look_at_screen")
    if before:
        snapshot.assert_called_once_with(TARGET.hwnd, FRAME, None)
    else:
        snapshot.assert_not_called()
    assert result == (JPEG if before and after else {"status": "unsafe_or_unavailable"})


@pytest.mark.parametrize(
    "positions,status,captures",
    [
        ([None], "outside_window", 0),
        ([(500, -30), None], "pointer_moved", 0),
        ([(500, -30), (500, -30), (501, -30)], "pointer_moved", 1),
        ([(500, -30)] * 3, "ok", 1),
    ],
)
def test_zoom_rechecks_pointer_before_and_after(monkeypatch, snapshot, positions, status, captures):
    monkeypatch.setattr(windows, "pointer_position", Mock(side_effect=positions))
    result = screen_worker._read(TARGET, "zoom_pointer")
    assert snapshot.call_count == captures
    assert result == (JPEG if status == "ok" else {"status": status})
    if captures:
        snapshot.assert_called_once_with(TARGET.hwnd, FRAME, positions[0])


def test_moved_or_resized_frame_rejected(monkeypatch, snapshot):
    monkeypatch.setattr(windows, "frame_bounds", Mock(side_effect=[FRAME, (0, 0, 1000, 500)]))
    assert screen_worker._read(TARGET, "look_at_screen") == {"status": "window_changed"}
    snapshot.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows subprocess launcher")
async def test_worker_protocol_carries_only_jpeg_as_bytes(monkeypatch):
    header = {
        "bounds": FRAME,
        "crop": JPEG.crop,
        "encoded_size": JPEG.encoded_size,
        "timings_ms": {"capture": 1.5},
    }
    raw = json.dumps(header).encode() + b"\n" + bytes(JPEG)
    child = Mock(returncode=0, communicate=AsyncMock(return_value=(raw, b"")))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    monkeypatch.setattr(windows, "frame_bounds", Mock(side_effect=[FRAME, None]))
    timings = {}
    result = await screen_worker.observe(TARGET, "look_at_screen", timings_ms=timings)
    assert bytes(result) == bytes(JPEG)
    assert result.bounds == FRAME
    assert result.full_size == (1000, 500)
    assert result.timings_ms == timings
    assert result.timings_ms["capture"] == 1.5
    assert await screen_worker.observe(TARGET, "look_at_screen") == {"status": "window_changed"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows subprocess launcher")
async def test_worker_protocol_keeps_labels_out_of_argv(monkeypatch):
    payload = {"result": {"status": "ok", "bounds": FRAME}, "timings_ms": {"read": 1.5}}
    child = Mock(
        returncode=0,
        communicate=AsyncMock(return_value=(json.dumps(payload).encode() + b"\n", b"")),
    )
    spawn = AsyncMock(return_value=child)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    timings = {}
    result = await screen_worker.observe(TARGET, "locate_control", "导出", timings_ms=timings)
    assert result == {"status": "ok", "bounds": FRAME}
    assert "导出" not in str(spawn.call_args.args)
    assert json.loads(child.communicate.call_args.args[0])["label"] == "导出"
    assert timings["read"] == 1.5
    assert "导出" not in str(timings)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows subprocess launcher")
async def test_cancelling_a_blocked_provider_terminates_the_interpreter(monkeypatch):
    # Replace the worker with a sleeping interpreter. Preserve the exact venv
    # launch parameters to catch a parent PID that belongs to a redirector.
    started = asyncio.Event()
    spawn = asyncio.create_subprocess_exec
    child = None

    async def blocked(executable, *args, **options):
        nonlocal child
        assert TARGET.title not in str(args)
        assert "GOOGLE_API_KEY" not in options["env"]
        script = "import os,time; print(os.getpid(), flush=True); time.sleep(10)"
        child = await spawn(executable, "-c", script, **options)
        assert int(await child.stdout.readline()) == child.pid
        started.set()
        return child

    monkeypatch.setenv("GOOGLE_API_KEY", "secret")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", blocked)
    job = asyncio.create_task(screen_worker.observe(TARGET, "inspect_pointer"))
    try:
        await asyncio.wait_for(started.wait(), 3)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(job, 2)
        assert child.returncode is not None
    finally:
        if child and child.returncode is None:
            child.kill()
            await child.wait()
