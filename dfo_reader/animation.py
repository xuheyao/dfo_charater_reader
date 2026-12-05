"""Strict readers for source .ani frame timing and explicit .ani.als layers.

No image-index sequence is promoted to an animation and no frame delay is
invented. Animation timing is in milliseconds as stored in the DELAY property.
Binary layout based on the MIT reference credited in research/pvf-format.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
import posixpath
import re
import struct
from typing import Any

from .pvf import ScriptSource, decode_text, normalize_path, token_sections, tokenize_text


class AnimationFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FrameLayer:
    image_path: str
    image_index: int
    x: int = 0
    y: int = 0
    z: int = 0
    role: str = "source"


@dataclass(frozen=True, slots=True)
class SourceFrame:
    number: int
    duration_ms: int | None
    image_path: str | None
    image_index: int | None
    x: int = 0
    y: int = 0
    layers: tuple[FrameLayer, ...] = ()
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation: float = 0.0
    rgba: tuple[int, int, int, int] = (255, 255, 255, 255)
    flip_type: int = 0
    graphic_effect: int = 0
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AnimationAttachment:
    animation_path: str
    alias: str
    start_frame: int | None
    layer: int | None
    operation: str
    raw_values: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Animation:
    source_path: str
    frames: tuple[SourceFrame, ...]
    loop: bool | None = None
    format: str = ""
    warnings: tuple[str, ...] = ()
    attachments: tuple[AnimationAttachment, ...] = ()
    properties: dict[str, Any] = field(default_factory=dict)

    @property
    def timing_verified(self) -> bool:
        return bool(self.frames) and all(f.duration_ms is not None and f.duration_ms >= 0 for f in self.frames)

    @property
    def total_duration_ms(self) -> int | None:
        return sum(f.duration_ms for f in self.frames) if self.timing_verified else None


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0

    def take(self, size: int) -> bytes:
        if size < 0 or self.offset + size > len(self.data):
            raise AnimationFormatError(f"Truncated animation at byte {self.offset} (requested {size}).")
        result = self.data[self.offset:self.offset + size]
        self.offset += size
        return result

    def unpack(self, fmt: str):
        return struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))[0]

    def string(self) -> str:
        size = self.unpack("i")
        if size > 1024 * 1024:
            raise AnimationFormatError(f"Unreasonable animation string length: {size}")
        return decode_text(self.take(size)).rstrip("\0")


_NODE_NAMES = {
    0: "loop", 1: "shadow", 3: "coord", 7: "image_rate", 8: "image_rotate", 9: "rgba",
    10: "interpolation", 11: "graphic_effect", 12: "delay", 13: "damage_type", 16: "play_sound",
    17: "preload", 18: "spectrum", 23: "set_flag", 24: "flip_type", 25: "loop_start",
    26: "loop_end", 27: "clip", 28: "operation",
}
_RESERVED_EMPTY = {2, 4, 5, 6, 19, 20, 21, 22}


def _property(reader: _Reader) -> tuple[str, Any]:
    offset = reader.offset
    kind = reader.unpack("H")
    name = _NODE_NAMES.get(kind, f"reserved_{kind}")
    if kind in (0, 1, 10):
        value = bool(reader.unpack("b"))
    elif kind in (3, 13, 24, 28):
        value = reader.unpack("H")
    elif kind == 7:
        value = (reader.unpack("f"), reader.unpack("f"))
    elif kind == 8:
        value = reader.unpack("f")
    elif kind == 9:
        value = tuple(reader.take(4))
    elif kind == 11:
        effect = reader.unpack("H")
        extra = tuple(reader.take(3)) if effect == 5 else (reader.unpack("h"), reader.unpack("h")) if effect == 6 else ()
        value = (effect, extra)
    elif kind in (12, 23, 26):
        value = reader.unpack("i")
    elif kind == 16:
        value = reader.string()
    elif kind == 18:
        value = {"enabled": reader.unpack("B"), "term": reader.unpack("i"),
                 "life_time": reader.unpack("i"), "rgba": tuple(reader.take(4)), "effect": reader.unpack("H")}
    elif kind == 27:
        value = tuple(reader.unpack("h") for _ in range(4))
    elif kind in _RESERVED_EMPTY or kind in (17, 25):
        value = True
    else:
        raise AnimationFormatError(f"Unsupported animation property {kind} at byte {offset}; parsing stopped to preserve frame boundaries.")
    return name, value


def parse_binary_animation(data: bytes, source_path: str = "") -> Animation:
    reader = _Reader(data)
    count = reader.unpack("H")
    resource_count = reader.unpack("H")
    if count > 30000 or resource_count > 10000:
        raise AnimationFormatError("Animation frame/resource count exceeds supported limits.")
    resources = tuple(reader.string().replace("\\", "/").lower() for _ in range(resource_count))
    property_count = reader.unpack("H")
    if property_count > 1000:
        raise AnimationFormatError("Invalid animation property count.")
    animation_properties = dict(_property(reader) for _ in range(property_count))
    frames = []
    warnings = []
    for index in range(count):
        box_count = reader.unpack("H")
        if box_count > 10000:
            raise AnimationFormatError(f"Invalid box count in animation frame {index}.")
        boxes = []
        for _ in range(box_count):
            box_type = reader.unpack("H")
            if box_type not in (14, 15):
                raise AnimationFormatError(f"Unsupported collision-box type {box_type} in frame {index}.")
            boxes.append((box_type, tuple(reader.unpack("i") for _ in range(6))))
        resource_id = reader.unpack("h")
        image_index = reader.unpack("H") if resource_id >= 0 else None
        if resource_id >= len(resources):
            raise AnimationFormatError(f"Frame {index} references missing resource {resource_id}.")
        image_path = resources[resource_id] if resource_id >= 0 else None
        x, y = reader.unpack("i"), reader.unpack("i")
        property_count = reader.unpack("H")
        if property_count > 1000:
            raise AnimationFormatError(f"Invalid property count in frame {index}.")
        properties = dict(_property(reader) for _ in range(property_count))
        properties["boxes"] = tuple(boxes)
        duration = properties.get("delay")
        if duration is None:
            warnings.append(f"Frame {index} has no explicit DELAY; source timing is unresolved.")
        elif duration < 0:
            warnings.append(f"Frame {index} has negative DELAY {duration}; runtime interpretation is unresolved.")
        scale = properties.get("image_rate", (1.0, 1.0))
        effect = properties.get("graphic_effect", (0, ()))
        layer = (FrameLayer(image_path, image_index, x, y),) if image_path is not None else ()
        frames.append(SourceFrame(index, duration, image_path, image_index, x, y, layer,
                                  scale[0], scale[1], properties.get("image_rotate", 0.0),
                                  properties.get("rgba", (255, 255, 255, 255)), properties.get("flip_type", 0),
                                  effect[0], properties))
    trailing = data[reader.offset:]
    if any(trailing):
        raise AnimationFormatError(f"Animation contains {len(trailing)} unparsed trailing bytes; this format variant is unsupported.")
    return Animation(source_path, tuple(frames), animation_properties.get("loop"), "binary-ani", tuple(warnings),
                     properties={"resources": resources, **animation_properties})


def parse_text_animation(text: str, source_path: str = "") -> Animation:
    sections = token_sections(tokenize_text(text))
    frames = []
    current = None
    properties: dict[str, Any] = {}
    warnings = []
    expected = None
    frame_properties: dict[str, Any] = {}

    def finish():
        if current is None:
            return
        image = frame_properties.get("image", ())
        path = str(image[0]).replace("\\", "/").lower() if image else None
        image_index = int(image[1]) if len(image) >= 2 else None
        pos = frame_properties.get("image pos", (0, 0))
        x, y = (int(pos[0]), int(pos[1])) if len(pos) >= 2 else (0, 0)
        values = frame_properties.get("delay", ())
        delay = int(values[0]) if values else None
        if delay is None:
            warnings.append(f"Frame {current} has no explicit DELAY; source timing is unresolved.")
        elif delay < 0:
            warnings.append(f"Frame {current} has negative DELAY {delay}; runtime interpretation is unresolved.")
        if path is not None and image_index is None:
            raise AnimationFormatError(f"Text animation frame {current} has IMAGE without an image index.")
        rate = frame_properties.get("image rate", (1.0, 1.0))
        rotate = frame_properties.get("image rotate", (0.0,))
        rgba = frame_properties.get("rgba", (255, 255, 255, 255))
        flip = frame_properties.get("flip type", (0,))
        layers = (FrameLayer(path, image_index, x, y),) if path is not None else ()
        frames.append(SourceFrame(current, delay, path, image_index, x, y, layers,
                                  float(rate[0]), float(rate[1]) if len(rate) > 1 else float(rate[0]),
                                  float(rotate[0]), tuple(int(v) for v in rgba), int(flip[0]) if isinstance(flip[0], int) else 0,
                                  properties=dict(frame_properties)))

    for name, tokens in sections:
        values = tuple(token.value for token in tokens if token.type != 9)
        match = re.fullmatch(r"frame\s*(\d+)", name)
        if match:
            finish()
            current = int(match.group(1))
            frame_properties = {}
        elif name == "frame max":
            expected = int(values[0]) if values else None
        elif current is not None:
            frame_properties[name] = values
        else:
            properties[name] = values
    finish()
    if not frames:
        raise AnimationFormatError("Text source has no [FRAME000] animation frames.")
    if expected is not None and expected != len(frames):
        raise AnimationFormatError(f"FRAME MAX says {expected}, but {len(frames)} frames were found.")
    if [f.number for f in frames] != list(range(len(frames))):
        warnings.append("Source frame labels are not contiguous; their source order has been retained.")
    loop_values = properties.get("loop", ())
    loop = bool(loop_values[0]) if loop_values and isinstance(loop_values[0], (int, float)) else None
    return Animation(source_path, tuple(frames), loop, "text-ani", tuple(warnings), properties=properties)


def parse_animation(data: bytes | str, source_path: str = "") -> Animation:
    if isinstance(data, str):
        return parse_text_animation(data, source_path)
    stripped = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith((b"#PVF_File", b"[FRAME", b"[LOOP", b"[SHADOW")) or data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return parse_text_animation(decode_text(data), source_path)
    return parse_binary_animation(data, source_path)


def resolve_reference(source: ScriptSource, owner: str, reference: str) -> str | None:
    reference = reference.replace("\\", "/").strip().strip("`\"'")
    # A relative ../ is valid when it resolves inside the virtual archive.
    # normalize_path still rejects an escape from the virtual archive root.
    candidates = [reference, posixpath.normpath(str(PurePosixPath(owner).parent / reference))]
    for candidate in candidates:
        try:
            normalized = normalize_path(candidate)
        except ValueError:
            continue
        if normalized in source:
            return normalized
    return None


def animation_attachments(source: ScriptSource, animation_path: str) -> tuple[AnimationAttachment, ...]:
    sidecar = animation_path + ".als"
    if sidecar not in source:
        return ()
    sections = token_sections(source.tokens(sidecar))
    aliases = {}
    result = []
    for name, tokens in sections:
        values = tuple(t.value for t in tokens if t.type != 9)
        if name in ("use animation", "use_animation") and len(values) >= 2:
            reference, alias = str(values[0]), str(values[1])
            aliases[alias] = resolve_reference(source, animation_path, reference) or reference
        elif name in ("add", "remove", "change"):
            alias = str(values[-1]) if values else ""
            result.append(AnimationAttachment(aliases.get(alias, ""), alias,
                                             int(values[0]) if len(values) >= 1 and isinstance(values[0], int) else None,
                                             int(values[1]) if len(values) >= 2 and isinstance(values[1], int) else None,
                                             name, values))
    return tuple(result)


def load_animation(source: ScriptSource, path: str) -> Animation:
    path = normalize_path(path)
    animation = parse_animation(source.get_bytes(path), path)
    attachments = animation_attachments(source, path)
    if attachments:
        animation = replace(animation, attachments=attachments,
                              warnings=animation.warnings + ("ALS layer references are available; runtime attachment synchronization is not simulated.",))
    return animation
