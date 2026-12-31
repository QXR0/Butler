"""A single, short-lived permission to render a mark. No pixels cross into Qt."""

import asyncio
import secrets
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic

from . import windows

GUIDE_TOOLS = {
    "guide_control": "只在用户请求视觉指引时调用。优先按唯一完整控件名定位并标注，找不到可截图再定位，重名先澄清。",
    "guide_image": "只在用户请求指引时，按最新截图返回的 image_id 和图中唯一可见目标的边界框标注。禁止猜测。",
}
STYLE = {"type": "STRING", "enum": ["circle", "arrow", "highlight"]}
PARAMETERS = {
    "guide_control": {
        "label": {"type": "STRING", "description": "控件的完整名称，例如 导出"},
        "style": STYLE,
    },
    "guide_image": {
        "image_id": {"type": "STRING", "description": "本次读图工具返回的 image_id 原文"},
        "box": {
            "type": "ARRAY",
            "items": {"type": "INTEGER"},
            "description": "相对所附图片的千分坐标 [上,左,下,右]，每项 0 到 1000。",
        },
        "style": STYLE,
    },
}


@dataclass(frozen=True)
class Evidence:
    source: str
    bounds: tuple
    crop: tuple
    digest: bytes = field(repr=False)
    token: str = field(default_factory=lambda: secrets.token_hex(4))
    expires: float = field(default_factory=lambda: monotonic() + 12)

    def matches(self, image):
        return (
            self.expires > monotonic()
            and self.crop == getattr(image, "crop", None)
            and self.bounds == image.bounds
            and self.digest == sha256(image).digest()
        )


@dataclass
class Mark:
    window: windows.Window
    bounds: tuple
    rect: tuple
    style: str
    completion: Future = field(default_factory=Future)
    revoked: bool = False

    def finish(self, shown: bool):
        try:
            self.completion.set_result(shown)
        except InvalidStateError:
            pass  # Timeout or revocation raced with the Qt acknowledgement.


class Guidance:
    def __init__(self, emit):
        self.emit = emit
        self.enabled = True
        self.generation = 0
        self.mark: Mark | None = None
        self.evidence: Evidence | None = None
        self.owner: str | None = None

    def clear(self):
        self.generation += 1
        self.evidence = self.owner = None
        if mark := self.mark:
            self.mark = None
            mark.revoked = True
            mark.finish(False)
            self.emit("guide", None)

    def prepare(self, call_id, source, image, result):
        if self.enabled and hasattr(image, "bounds") and image.bounds:
            self.evidence = Evidence(source, image.bounds, image.crop, sha256(image).digest())
            self.owner = call_id
            result["image_id"] = self.evidence.token

    async def locate(self, window, name, args, call_id, observe, valid):
        if not self.enabled:
            return {"status": "guide_disabled"}
        if not isinstance(args, dict) or set(args) != PARAMETERS[name].keys():
            return {"status": "invalid_request"}
        style = args["style"]
        if style not in STYLE["enum"]:
            return {"status": "invalid_request"}
        evidence = self.evidence
        if name == "guide_control":
            label = args["label"]
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 160:
                return {"status": "invalid_request"}
        else:
            from .guide import map_box

            if (
                not evidence
                or evidence.token != args["image_id"]
                or evidence.expires <= monotonic()
            ):
                return {"status": "stale_image"}
            bounds = evidence.bounds
            rect = map_box(bounds, evidence.crop, args["box"])
            if not rect:
                return {"status": "invalid_request"}

        self.clear()
        self.owner = call_id
        generation = self.generation
        if name == "guide_control":
            bounds = windows.frame_bounds(window)
            if not bounds:
                return {"status": "unavailable"}
            info = await observe(window, "locate_control", label.strip())
            if info["status"] != "ok":
                return {"status": info["status"]}
            rect = info["bounds"]
        else:
            # Only a local comparison. Never forward or retain the verification frame.
            if not evidence.matches(await observe(window, evidence.source)):
                return {"status": "stale_image"}
        if not valid() or generation != self.generation or windows.frame_bounds(window) != bounds:
            return {"status": "revoked"}

        self.mark = mark = Mark(window, bounds, rect, style)
        self.emit("guide", mark)
        try:
            async with asyncio.timeout(1.5):
                if await asyncio.wrap_future(mark.completion) and not mark.revoked and valid():
                    return {"status": "ok", "shown": True}
        except BaseException:
            if mark is self.mark:
                self.clear()
            raise
        if mark is self.mark:
            self.clear()
        return {"status": "not_visible"}
