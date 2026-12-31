"""Windows desktop acceptance with synthetic input, fake Gemini and the local A40.

Runs a real Desktop worker, real Qt controls/overlay/character and optionally
the user's local loopback converter. Never opens a hardware audio stream.
"""

import argparse
import asyncio
import json
import logging
import os
import statistics
import tempfile
import time
from contextlib import ExitStack
from time import monotonic
from unittest.mock import patch

from google.genai import live as sdk
from loguru import logger
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from butler import live, windows
from butler.__main__ import Desktop
from butler.metrics import CallMetrics
from butler.settings import Settings
from butler.ui import MainWindow
from tests.fake_live import FakeWebSocket
from tests.live_cards import card
from tests.manual_live import Devices
from tests.manual_rvc import URL, load_fixture


async def accept(app, use_rvc):
    class Wire(FakeWebSocket):
        async def send(self, data):
            if "realtime_input" not in json.loads(data):
                await super().send(data)

    wire, audio = Wire(), Devices()
    metrics, frames, lips = [], [], []
    if use_rvc:
        voice_id, clip = load_fixture()
    else:
        voice_id, clip = "", (b"\x80\x12" * 480 + b"\0" * 960) * 25
    settings = Settings("synthetic", voice_url=URL if use_rvc else "invalid", gemini_voice="Leda")
    with ExitStack() as stack:
        temp = stack.enter_context(tempfile.TemporaryDirectory())
        preferences = QSettings(temp + "/test.ini", QSettings.Format.IniFormat)
        stack.enter_context(patch.object(live.pyaudio, "PyAudio", return_value=audio))
        stack.enter_context(patch.object(sdk, "ws_connect", wire.connect))
        stack.enter_context(patch.object(Settings, "load", return_value=settings))
        stack.enter_context(
            patch.object(CallMetrics, "save", lambda value, _: metrics.append(value))
        )
        window = MainWindow()
        window.setWindowTitle("Butler · 合成窗口验收")
        desktop = Desktop(window, pet_settings=preferences)
        companion = desktop.companion
        window.show()

        def record():
            now = monotonic()
            frames.append(now)
            if companion.pet._pose.mouth > 0.04:
                lips.append(now)

        last_input = 0

        async def wait(predicate, seconds=12):
            nonlocal last_input
            deadline = monotonic() + seconds
            while not predicate():
                app.processEvents()
                if window._call == "connected" and monotonic() - last_input >= 0.02:
                    audio.callback(bytes(640), 320, None, 0)
                    last_input = monotonic()
                if monotonic() > deadline or window._call == "error" or window._voice == "error":
                    raise RuntimeError(
                        f"step failed: {stage}, {window._call}, {window._voice}, {window._call_message}"
                    )
                await asyncio.sleep(0.004)

        async def duration(seconds):
            end = monotonic() + seconds
            await wait(lambda: monotonic() >= end, seconds + 1)

        async def resources(label, seconds=2):
            frames.clear()
            start, cpu = monotonic(), time.process_time()
            await duration(seconds)
            diffs = [round(1000 * (b - a), 1) for a, b in zip(frames, frames[1:], strict=False)]
            print(
                label,
                "cpu % core",
                round((time.process_time() - cpu) * 100 / (monotonic() - start), 1),
                "frames",
                len(frames),
                "median interval ms",
                statistics.median(diffs) if diffs else None,
                flush=True,
            )

        def enqueue(func, *args):
            desktop._loop.call_soon_threadsafe(func, *args)

        async def check_reply(call_id):
            pending = asyncio.run_coroutine_threadsafe(wire.result(call_id), desktop._loop)
            await wait(pending.done)
            message = pending.result()
            assert message.get("shown"), message["status"]

        try:
            stage = "startup"
            assert companion is not None
            companion.timer.timeout.connect(record)
            pet = companion.pet
            print(
                "PID",
                os.getpid(),
                "visible",
                pet.isVisible(),
                "local model",
                bool(pet._model),
                flush=True,
            )
            assert pet.isVisible() and not audio.opened
            await wait(window.start.isEnabled)
            if use_rvc:
                await wait(lambda: window.models.findData(voice_id) >= 0)
                window.models.setCurrentIndex(window.models.findData(voice_id))
            await resources("idle pet")
            window.pet_enabled.click()
            await resources("idle hidden")
            window.pet_enabled.click()
            pet.set_passthrough(True)
            assert pet.passthrough
            pet.set_passthrough(False)
            assert not pet.passthrough and not lips
            for route in ["original", "A40"] if use_rvc else ["original"]:
                stage = route + " connect"
                if route == "A40":
                    window.switch.click()
                    await wait(lambda: window._voice == "active", 30)
                window.start.click()
                await wait(lambda: window._call == "connected")
                assert not window._shared
                stage = route + " guide"
                async with card("guide", "0000") as target:
                    with patch.object(windows, "list_windows", return_value=[target.window]):
                        window.choose_window.click()
                        dialog = window.window_dialog
                        await wait(lambda dlg=dialog: dlg.windows.count() == 1)
                        dialog.windows.setCurrentRow(0)
                        dialog.confirm.click()
                        await wait(lambda: bool(window._shared))

                    def guide(route=route):
                        wire.tool("guide_control", route, label="导出", style="circle")

                    enqueue(guide)
                    await check_reply(route)
                    await wait(lambda: companion.point and abs(pet._pose.gesture) > 0.4)
                    stage = route + " playback"
                    for visible in (True, False):
                        if visible != window.pet_enabled.isChecked():
                            window.pet_enabled.click()
                        lips.clear()
                        audio.out.clear()
                        start, cpu = monotonic(), time.process_time()
                        enqueue(lambda: wire.output(clip, turnComplete=True))
                        await wait(lambda: bool(audio.out))
                        if visible:
                            await wait(lambda: bool(lips))
                            window.mute.click()
                            await wait(lambda: window._muted and companion.point is None)
                            muted = monotonic()
                            await wait(lambda muted=muted: lips[-1] > muted + 0.08)
                            window.mute.click()
                            await wait(lambda: not window._muted)
                        await duration(1.25)
                        print(
                            route,
                            "pet",
                            visible,
                            "first voice ms",
                            round((audio.out[0] - start) * 1000),
                            "on ms",
                            round((lips[0] - audio.out[0]) * 1000) if lips else None,
                            "off ms",
                            round((lips[-1] - audio.out[-1] - 0.02) * 1000) if lips else None,
                            "cpu % core",
                            round((time.process_time() - cpu) * 100 / (monotonic() - start), 1),
                            flush=True,
                        )
                        if not visible:
                            assert not lips
                    window.pet_enabled.click()
                    stage = route + " interrupt"
                    lips.clear()
                    enqueue(wire.output, clip)
                    await wait(lambda: bool(lips))
                    gen = companion.animation.playout.generation
                    enqueue(lambda: wire.output(clip[:960], interrupted=True))
                    enqueue(lambda: wire.output(clip[:960], turnComplete=True))
                    await wait(lambda gen=gen: companion.animation.playout.generation > gen)
                    await duration(0.06)
                    lips.clear()
                    await duration(0.35)
                    assert not lips
                    window.stop_share.click()
                    await wait(lambda: not window._shared)
                    assert not companion.point
                stage = route + " hangup"
                window.hangup.click()
                await wait(lambda: window._call == "idle")
                assert pet.isVisible() and all(stream["closed"] for stream in audio.opened)
                m = metrics[-1]
                assert not (m.queue_drops or m.voice_failures or m.server_dropped_samples)
                print(route, "mute, interruption, release OK", flush=True)
            window.start.click()
            await wait(lambda: window._call == "connected")
            assert not window._shared and not companion.point
        finally:
            window.close()
            desktop.shutdown()
            app.processEvents()
        assert not desktop._thread.is_alive() and not pet.isVisible()
        assert all(stream["closed"] for stream in audio.opened)
        print("redial and close OK", flush=True)


if __name__ == "__main__":
    logger.remove()
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument("--rvc", action="store_true")
    app = QApplication([])
    asyncio.run(accept(app, parser.parse_args().rvc))
