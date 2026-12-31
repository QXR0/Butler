"""Offline safety checks. Do not call any real UI Automation or capture API."""

import asyncio
import sys
from unittest.mock import Mock

import pytest

from butler import screen_worker, window_capture, windows

TARGET = windows.Window(101, 102, "example.exe", "local caption")


@pytest.mark.parametrize("before,after", [(False, False), (True, False), (True, True)])
def test_sensitive_before_or_after_capture_discards_image(monkeypatch, before, after):
    snapshot = Mock(return_value=b"jpeg")
    monkeypatch.setattr(window_capture, "capture_jpeg", snapshot)
    monkeypatch.setattr(windows, "valid", lambda _: True)
    monkeypatch.setattr(windows, "safe_for_capture", Mock(side_effect=[before, after]))
    result = screen_worker._read(TARGET, "look_at_screen")
    if before:
        snapshot.assert_called_once_with(TARGET.hwnd)
    else:
        snapshot.assert_not_called()
    assert result == (b"jpeg" if before and after else {"status": "unsafe_or_unavailable"})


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
