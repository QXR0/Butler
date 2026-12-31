"""Local configuration. A refresh re-reads the file without changing the environment."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    api_key: str = field(default="", repr=False)
    model: str = "models/gemini-live-1"
    voice_url: str = "http://127.0.0.1:18888"
    gemini_voice: str = ""

    @classmethod
    def load(cls, path: Path = ROOT / ".env") -> "Settings":
        try:
            values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
        except (OSError, UnicodeError):
            values = {}

        def read(name: str, default: str = "") -> str:
            return (os.environ.get(name) or values.get(name) or "").strip() or default

        return cls(
            read("GOOGLE_API_KEY"),
            read("GEMINI_LIVE_MODEL", cls.model),
            read("VCCLIENT_URL", cls.voice_url),
            read("BUTLER_GEMINI_VOICE"),
        )
