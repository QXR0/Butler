"""Opt-in Windows rendering alongside the real Live trial, using isolated preferences."""

import asyncio
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic, process_time

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from butler.companion import Companion
from butler.guide import GuideOverlay
from butler.ui import MainWindow


class Visuals:
    def __init__(self, trial):
        self.trial = trial
        self.app = QApplication.instance() or QApplication([])
        self.app.setQuitOnLastWindowClosed(False)
        self.scratch = TemporaryDirectory()
        self.window = MainWindow()
        self.overlay = GuideOverlay()
        self.overlay.target_changed.connect(self.track)
        self.companion = Companion(
            self.window,
            QSettings(self.scratch.name + "/state.ini", QSettings.Format.IniFormat),
        )
        self.companion.animation.event("playout", trial.call.playout)
        self.companion.timer.timeout.connect(self.frame)
        self.reset()
        self.rendered = []

    def reset(self):
        self.mouth = []
        self.gaze = False
        self.errors = []

    def __enter__(self):
        self.started, self.cpu = monotonic(), process_time()
        self.task = asyncio.create_task(self.pump())
        print("Qt pet", self.companion.pet.isVisible(), flush=True)
        return self

    def __exit__(self, *_):
        self.task.cancel()
        self.overlay.clear()
        self.companion.shutdown()
        self.window.close()
        self.app.processEvents()
        self.scratch.cleanup()
        elapsed = monotonic() - self.started
        if len(self.rendered) > 1:
            gaps = [
                round(1000 * (b - a), 2)
                for a, b in zip(self.rendered, self.rendered[1:], strict=False)
            ]
            print(
                "Qt",
                dict(
                    seconds=round(elapsed, 2),
                    frames=len(gaps) + 1,
                    median_ms=median(gaps),
                    p95_ms=sorted(gaps)[int(len(gaps) * 0.95)],
                    max_ms=max(gaps),
                    cpu_core_percent=round(100 * (process_time() - self.cpu) / elapsed, 2),
                ),
                flush=True,
            )

    async def pump(self):
        self.window.set_call("connected")
        while True:
            self.app.processEvents()
            await asyncio.sleep(0.005)

    def event(self, name, *args):
        if name == "guide":
            mark = args[0]
            if mark is None:
                self.overlay.clear()
            elif not mark.revoked:
                shown = self.overlay.show_target(mark.window, mark.bounds, mark.rect, mark.style)
                if shown:
                    x, y = self.companion.point
                    a, b, c, d = mark.bounds
                    self.errors.append(round(max(abs(x - (a + c) / 2), abs(y - (b + d) / 2)), 1))
                mark.finish(shown)
        elif name in ("shared", "reading"):
            self.companion.animation.event(name, args[0])
            if name == "shared" and not args[0]:
                assert self.companion.point is None

    def track(self, point):
        self.companion.point = point

    def frame(self):
        now = monotonic()
        self.rendered.append(now)
        pose = self.companion.pet._pose
        if self.companion.point and abs(pose.gesture) > 0.3:
            self.gaze = True
        if pose.mouth > 0.04:
            self.mouth.append(now)

    def score(self, audio, cut=None):
        result = dict(gaze=self.gaze, center_px=self.errors, mouth_frames=len(self.mouth))
        if audio and self.mouth:
            result["lip_on_ms"] = round((self.mouth[0] - audio[0]) * 1000)
            result["lip_off_ms"] = round((self.mouth[-1] - audio[-1] - 0.02) * 1000)
        if cut:
            result["late_lips"] = sum(cut + 0.04 < t < cut + 0.5 for t in self.mouth)
        return result
