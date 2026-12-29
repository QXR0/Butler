"""One fixed-schema local record per call. Never pass credentials, text or audio here."""

import json
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

from .settings import ROOT


@dataclass
class CallMetrics:
    call_id: int
    started: float = field(default_factory=monotonic)
    connected_ms: int | None = None
    reconnects: int = 0
    interruptions: int = 0
    discarded_frames: int = 0
    queue_drops: int = 0
    server_dropped_samples: int = 0
    voice_failures: int = 0
    first_output_ms: dict[str, list[int]] = field(
        default_factory=lambda: {"original": [], "rvc": []}
    )

    def connected(self) -> None:
        if self.connected_ms is None:
            self.connected_ms = round((monotonic() - self.started) * 1000)

    def save(self, failed: bool, path: Path = ROOT / "logs" / "calls.jsonl") -> None:
        report = {
            "call_id": self.call_id,
            "duration_ms": round((monotonic() - self.started) * 1000),
            "connected_ms": self.connected_ms,
            "failed": failed,
            "reconnects": self.reconnects,
            "interruptions": self.interruptions,
            "discarded_frames": self.discarded_frames,
            "queue_drops": self.queue_drops,
            "server_dropped_samples": self.server_dropped_samples,
            "voice_failures": self.voice_failures,
            "first_model_pcm_to_output_queue_ms": self.first_output_ms,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as out:
                print(json.dumps(report, separators=(",", ":")), file=out)
        except OSError:
            # A read-only install must not interfere with hanging up.
            pass
