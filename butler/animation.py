"""Non-blocking transfer of final playout levels from asyncio to Qt."""

from dataclasses import dataclass
from math import isfinite, log10, sqrt
from time import monotonic


@dataclass(frozen=True, slots=True)
class Level:
    start: float
    end: float
    opening: float


class Playout:
    """Single writer on the call loop. Qt reads an immutable bounded snapshot."""

    def __init__(self):
        self.generation = 0
        self._levels: tuple[Level, ...] = ()

    def reset(self):
        self.generation += 1
        self._levels = ()

    def written(self, generation, pcm, rate, started, finished, latency):
        if generation != self.generation or not pcm or len(pcm) % 2 or rate <= 0:
            return
        samples = memoryview(pcm).cast("h")
        duration = len(samples) / rate
        latency = latency if isfinite(latency) and 0 <= latency <= 1 else 0
        # A blocking device can accept a burst, then wait for buffer space.
        # Schedule the first sample and keep adjacent writes in stream order.
        start = max(started, finished - duration) + latency
        previous = self._levels[-1] if self._levels else None
        if previous and previous.end > start + 1:
            # A driver clock jump must not leave future speech behind newer blocks.
            self._levels = ()
            previous = None
        if previous and start - 0.045 < previous.end:
            start = max(previous.end, start)
            value = previous.opening
        else:
            value = 0
        # PCM never reaches the renderer. ~20 ms blocks after Pipecat resampling.
        rms = sqrt(sum(x * x for x in samples) / len(samples))
        db = 20 * log10(max(1, rms) / 32768)
        target = min(1.0, max(0.0, (db + 43) / 29))
        value += (target - value) * (0.79 if target > value else 0.43)
        if value < 0.04:
            value = 0
        self._levels = (*self._levels[-79:], Level(start, start + duration, value))

    def sample(self, now):
        peak = opening = 0.0
        found = False
        for level in reversed(self._levels):
            if level.start > now:
                continue
            if now - level.end > 0.24:
                break
            if not found:
                opening = level.opening * max(0.0, 1 - max(0, now - level.end) / 0.06)
                found = True
            peak = max(peak, level.opening)
        return opening, peak


class Animation:
    """Transient reactions to call events and voice dynamics. No transcription."""

    def __init__(self):
        self.playout: Playout | None = None
        self._generation = 0
        self._busy_until = self._reaction_until = 0
        self._reaction = "neutral"

    def event(self, name, value):
        now = monotonic()
        if name == "playout":
            self.playout = value
            self._generation = value.generation
        if name == "reading":
            if value in ("reading", "capturing", "zooming", "locating"):
                self._busy_until = now + 6
            elif value in ("sent", "done"):
                self._busy_until = now + 2.5
            else:
                self._busy_until = 0
                if value == "failed":
                    self._reaction, self._reaction_until = "nervous", now + 1
        elif name == "call":
            self._busy_until = self._reaction_until = 0
            if value == "connected":
                self._reaction, self._reaction_until = "happy", now + 1.2
            elif value in ("error", "reconnecting"):
                self._reaction, self._reaction_until = "nervous", now + 1.5
            elif value in ("ending", "idle"):
                self.playout = None
        elif name in ("muted", "shared"):
            self._busy_until = 0
        elif name == "voice" and value == "error":
            self._reaction, self._reaction_until = "nervous", now + 1.5

    def pose(self, connected, muted, now=None):
        now = monotonic() if now is None else now
        if self.playout and self.playout.generation != self._generation:
            self._generation = self.playout.generation
            self._busy_until = self._reaction_until = 0
        expression = self._reaction if now < self._reaction_until else "neutral"
        if not connected:
            return "idle", 0, expression
        mouth, peak = self.playout.sample(now) if self.playout else (0, 0)
        if peak:
            self._busy_until = 0
            if peak > 0.9:
                expression = "surprised"
            elif peak > 0.65:
                expression = "happy"
            elif peak < 0.22:
                expression = "shy"
            return "speaking", mouth, expression
        if now < self._busy_until:
            return "thinking", 0, expression
        return ("idle" if muted else "listening"), 0, expression
