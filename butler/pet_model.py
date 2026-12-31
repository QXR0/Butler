"""Read a bounded, data-only local bundle of aligned, transparent PNG layers."""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QImageReader

from .pet_art import CANVAS, Pose
from .pet_rig import Atlas, read_rig

_REQUIRED = {"base", "eyes", "blink", "closed", "open"}
_OPTIONAL = {
    "pupils",
    "half",
    "happy",
    "shy",
    "nervous",
    "surprised",
    "thinking",
    "listening",
    "left",
    "right",
}


@dataclass
class Model:
    name: str
    layers: dict[str, QImage]

    def draw(self, painter, pose: Pose):
        size = self.layers["base"].size()
        scale = min(300 / size.width(), 372 / size.height())
        frame = QRectF(0, 0, size.width() * scale, size.height() * scale)
        frame.moveCenter(CANVAS.center())
        painter.save()
        painter.translate(pose.lean, pose.lift)
        painter.translate(160, 320)
        painter.rotate(pose.tilt * 0.5)
        painter.translate(-160, -320)

        def draw(layer, dx=0, dy=0):
            if layer in self.layers:
                painter.drawImage(frame.translated(dx, dy), self.layers[layer])

        draw("base")
        if pose.blink > 0.5:
            draw("blink")
        else:
            draw("eyes")
            draw(
                "pupils", pose.gaze_x * frame.width() * 0.015, pose.gaze_y * frame.height() * 0.008
            )
        if pose.mouth <= 0.04:
            draw("closed")
        elif pose.mouth < 0.55 and "half" in self.layers:
            draw("half")
        else:
            draw("open")
        draw(pose.expression)
        if abs(pose.gesture) > 0.5:
            draw("left" if pose.gesture < 0 else "right")
        elif pose.think > 0.5:
            draw("thinking")
        elif pose.listen > 0.5:
            draw("listening")
        painter.restore()


def _layer(path: Path, value, count: int):
    if (
        not isinstance(value, str)
        or Path(value).name != value
        or not value.lower().endswith(".png")
        or ":" in value
        or os.path.isreserved(value)
    ):
        raise ValueError("图层必须是清单同目录内的 PNG 文件名。")
    file = path.parent / value
    if file.is_symlink() or not file.is_file() or file.stat().st_size > 8 * 1024**2:
        raise ValueError("图层缺失、使用链接或超过 8 MiB。")
    reader = QImageReader(str(file), b"PNG")
    reader.setAutoDetectImageFormat(False)
    size = reader.size()
    if (
        size.isEmpty()
        or max(size.width(), size.height()) > 2048
        or count * size.width() * size.height() > 16 * 1024**2
    ):
        raise ValueError("PNG 无效、长边超过 2048 或总像素超过 16 Mi。")
    image = reader.read()
    if image.isNull() or image.size() != size or not image.hasAlphaChannel():
        raise ValueError("图层无法解码或缺少透明通道。")
    layer = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    offset = 3 if sys.byteorder == "little" else 0
    alpha = bytes(layer.constBits())[offset::4]
    if alpha.count(0) == len(alpha) or alpha.count(255) == len(alpha):
        raise ValueError("图层为空或完全不透明。")
    return layer


def _read_model(path: Path) -> Model | Atlas:
    if path.drive.startswith("\\\\") or path.resolve().drive.startswith("\\\\"):
        raise ValueError("请选择本机磁盘上的角色包。")
    if path.is_dir():
        path /= "model.json"
    if path.suffix.lower() != ".json" or path.is_symlink() or not path.is_file():
        raise ValueError("请选择角色包内的 JSON 清单。")
    if path.stat().st_size > 16 * 1024:
        raise ValueError("角色清单超过 16 KiB。")
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict) or manifest.get("format") not in (
        "butler-png-1",
        "butler-rig-1",
        "butler-doll-1",
    ):
        raise ValueError("仅支持 butler-png-1、butler-rig-1 或 butler-doll-1 角色包。")
    name, layers = manifest.get("name"), manifest.get("layers")
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name.strip()) <= 32:
        raise ValueError("请提供 1 至 32 个字符的角色名。")
    if manifest["format"] != "butler-png-1":
        atlas = _layer(path, manifest.get("atlas"), 1)
        return read_rig(name.strip(), atlas, manifest)
    if not isinstance(layers, dict) or not _REQUIRED <= layers.keys():
        raise ValueError("缺少基本图层，请提供 base、eyes、blink、closed 和 open。")
    if layers.keys() - _REQUIRED - _OPTIONAL:
        raise ValueError("角色包包含未知图层。")
    images = {key: _layer(path, value, len(layers)) for key, value in layers.items()}
    if any(image.size() != images["base"].size() for image in images.values()):
        raise ValueError("同一角色的所有图层必须使用相同画布尺寸。")
    return Model(name.strip(), images)


def read_model(path: str | Path) -> Model | Atlas:
    try:
        return _read_model(Path(path))
    except (OSError, RuntimeError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("无法读取角色，请检查本机角色包和 UTF-8 清单。") from exc


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="离线检查 Butler 分层 PNG 角色包")
    parser.add_argument("manifest", type=Path, help="角色包文件夹或清单文件")
    try:
        model = read_model(parser.parse_args().manifest)
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print("校验通过。")
