"""Read the client's self-contained SkillReplay rendering recordings.

This format was checked against client files with versions 1.0 through 1.7. The
recorded counter is preserved as ticks: it is NOT an ANI DELAY or a claim about
the current game's speed. No game executable or process is used.

The coordinate buffer keeps the untransformed image-canvas top-left P. The IMG
parameters keep a local transform pivot O: its screen position is P + O. A
cropped pixel is rendered at P + O + transform(crop - O), not P +
transform(crop - O). These original fields are never combined or rewritten by
the parser. New dictionary structure is understood through v1.7, but unresolved
commands, indices or clock rules still reject a complete recording.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
from pathlib import Path
import struct
import zlib


class ReplayFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ReplayLayer:
    image_path: str
    image_index: int
    x: int
    y: int
    origin_x: float
    origin_y: float
    scale_x: float
    scale_y: float
    rotation: float
    rgba: tuple[int, int, int, int]
    blend: int
    role: str
    command_id: int
    state_pushes: tuple[tuple[int, int], ...] = ()
    shader: bytes = b""
    flags: tuple[int, int, int] = (0, 0, 0)
    draw_opcode: int = 3
    source_payload: bytes = b""


@dataclass(frozen=True, slots=True)
class ReplayFrame:
    tick: int
    duration_ticks: int | None
    layers: tuple[ReplayLayer, ...]
    command_ids: tuple[int, ...]
    clip_events: tuple[tuple[int, tuple[int, int, int, int]], ...] = ()
    source_positions: tuple[tuple[int, int], ...] = ()

    @property
    def raw_tick(self) -> int:
        return self.tick


@dataclass(frozen=True, slots=True)
class UnknownCommand:
    command_id: int
    byte_length: int
    leading_opcode: int
    references: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class SkillReplay:
    source_path: str
    version: float
    frames: tuple[ReplayFrame, ...]
    strings: tuple[str, ...]
    duration_ticks: int
    unknown_commands: tuple[UnknownCommand, ...]
    warnings: tuple[str, ...]
    tick_unit: str = "unverified"
    header_duration_ticks: int | None = None
    viewport: tuple[int, int, int, int] | None = None
    recorded_clip_rects: tuple[tuple[tuple[int, int, int, int], int], ...] = ()
    command_payloads: tuple[tuple[int, bytes], ...] = ()
    string_presence: tuple[bool, ...] = ()

    @property
    def duration_ms(self) -> None:
        """Counter units have not been independently established as milliseconds."""
        return None


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.data):
            raise ReplayFormatError(f"Truncated replay at byte {self.pos}, requested {count}.")
        value = self.data[self.pos:self.pos + count]
        self.pos += count
        return value

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def u16(self) -> int:
        return struct.unpack("<H", self.take(2))[0]


def _inflate(data: bytes, limit: int) -> bytes:
    decoder = zlib.decompressobj()
    try:
        value = decoder.decompress(data, limit + 1)
    except zlib.error as error:
        raise ReplayFormatError("Invalid SkillReplay zlib block.") from error
    if len(value) > limit or not decoder.eof or decoder.unconsumed_tail:
        raise ReplayFormatError("Replay block is truncated or exceeds the decoded-size limit.")
    if decoder.unused_data:
        raise ReplayFormatError("Replay block has unparsed compressed bytes.")
    return value


def _dictionary(data: bytes, version: float = 1.4) -> tuple[dict[int, bytes], tuple[str, ...], tuple[bool, ...]]:
    reader = _Reader(data)
    count = reader.u32()
    if count > 500_000:
        raise ReplayFormatError("Replay command dictionary is too large.")
    previous: dict[int, bytes] = {}
    commands = {}
    sparse = version >= 1.4999
    for _ in range(count):
        key = reader.u32()
        size = reader.u16() if sparse else reader.u32()
        if (not sparse and key >= count) or key in commands or not 4 <= size <= 1024 * 1024:
            raise ReplayFormatError("Invalid or duplicate replay command dictionary entry.")
        encoded = reader.take(size)
        # The previous decoded entry of the same length in serialization order
        # is the base.
        # Dictionary ID order is unrelated to serialization order.
        base = previous.get(size, bytes(size))
        decoded = bytes(a ^ b for a, b in zip(encoded, base))
        previous[size] = decoded
        commands[key] = decoded
    string_count = reader.u32()
    if string_count > 200_000:
        raise ReplayFormatError("Replay string dictionary is too large.")
    strings = []
    presence = []
    for _ in range(string_count):
        if sparse:
            present = reader.take(1)[0]
            if present not in (0, 1):
                raise ReplayFormatError("Invalid replay string-slot presence flag.")
            presence.append(bool(present))
            if not present:
                strings.append("")
                continue
            size = reader.u16()
        else:
            presence.append(True)
            size = reader.u32()
        if size > 8192:
            raise ReplayFormatError("Replay resource name is too long.")
        raw = reader.take(size)
        if reader.take(1) != b"\0":
            raise ReplayFormatError("Replay string terminator is missing.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp949", errors="replace")
        strings.append(text)
    if reader.pos != len(data):
        raise ReplayFormatError("Unparsed bytes after the replay command/string dictionaries.")
    return commands, tuple(strings), tuple(presence)


@dataclass(frozen=True, slots=True)
class _Draw:
    string_id: int
    image_index: int
    argb: int
    blend: int
    rotation: float
    scale_x: float
    scale_y: float
    origin_x: float
    origin_y: float
    flags: tuple[int, int, int]
    states: tuple[tuple[int, int], ...]
    shader: bytes
    opcode: int
    source_payload: bytes


def _draws(payload: bytes) -> tuple[_Draw, ...] | None:
    """Walk observed image/state/shader instructions; keep others explicit.

    Opcode 0 pushes an integer rendering property, not a translation. Opcode 19
    contains shader state whose visual effect remains unimplemented by this
    parser. Its complete activation, including variable constants, is preserved
    on the draw instruction.
    """
    if len(payload) < 12:
        return None
    reader = _Reader(payload)
    states = []
    shader = b""
    result = []
    while reader.pos < len(payload):
        start = reader.pos
        opcode = reader.u32()
        if opcode == 0:
            if len(payload) - reader.pos < 8:
                return None if not result else _unsupported("Truncated replay state push.")
            states.append((reader.u32(), reader.u32()))
        elif opcode == 1:
            if not states:
                # A shader-only definition can restore an external property
                # stack (AdvancedDragon uses activation + PopProperty). With
                # no IMG in this definition, retain it as an opaque command;
                # never accept a local image-group underflow this way.
                if not result and shader and reader.pos == len(payload):
                    return None
                raise ReplayFormatError("Replay rendering-state stack underflow.")
            states.pop()
        elif opcode == 2:
            reader.take(8)  # Recorded clipping rectangle; retained as limitation.
        elif opcode in (3, 4):
            size = reader.u32()
            if size not in (39, 48):
                raise ReplayFormatError(f"Unsupported replay image instruction size {size}.")
            raw = reader.take(size)
            sid, index, argb, blend = struct.unpack_from("<4I", raw)
            rotation, sx, sy, ox, oy = struct.unpack_from("<5f", raw, 16)
            if not all(math.isfinite(v) for v in (rotation, sx, sy, ox, oy)):
                raise ReplayFormatError("Replay image transform contains a non-finite value.")
            result.append(_Draw(sid, index, argb, blend, rotation, sx, sy, ox, oy,
                                tuple(raw[36:39]), tuple(states), shader, opcode, raw))
        elif opcode == 19:
            # Header: opcode, u8 activation, u32 tag/count, u8 opaque flag,
            # four opaque bytes, u32 parameter kind (4 or 6). The constants
            # are followed by exactly kind additional f32 parameters. The old
            # 50-byte observation is count=1, kind=6, not a fixed-size header.
            # A source may activate/reset a shader without drawing an image.
            prefix = reader.take(18)
            constant_count = struct.unpack_from("<I", prefix, 5)[0]
            parameter_kind = struct.unpack_from("<I", prefix, 14)[0]
            if prefix[0] != 1 or constant_count > 4096 or parameter_kind not in (4, 6):
                raise ReplayFormatError("Unsupported replay shader activation header.")
            reader.take(4 * (constant_count + parameter_kind))
            shader = payload[start:reader.pos]
        elif opcode == 20:
            shader = b""
        else:
            if result:
                raise ReplayFormatError(f"Unsupported opcode {opcode} after a replay image instruction.")
            return None
    if states:
        raise ReplayFormatError("Replay rendering-state stack is unbalanced.")
    return tuple(result)


def _unsupported(message: str):
    raise ReplayFormatError(message)


def _role(path: str) -> str:
    if "/interface" in path or path.startswith("interface/"):
        return "interface"
    if "/equipment/" in path or "/atequipment/" in path:
        return "body" if "/skin/" in path else "clothes"
    if any(piece in path for piece in ("/effect/", "/ateffect/", "/commoneffect", "/passiveobject/")):
        return "effects"
    return "scene"


def parse_replay(data: bytes, source_path: str = "", *, max_decoded_bytes: int = 128 * 1024 * 1024) -> SkillReplay:
    if max_decoded_bytes <= 0:
        raise ReplayFormatError("Replay decoded-size limit must be positive.")
    if len(data) < 22 or len(data) > 64 * 1024 * 1024:
        raise ReplayFormatError("Replay file is truncated or exceeds the input-size limit.")
    checksum, size = struct.unpack_from("<2I", data)
    if size != len(data) - 8 or zlib.crc32(data[8:]) != checksum:
        raise ReplayFormatError("SkillReplay payload length or CRC32 does not match.")
    if data[8] != 1 or data[13] != 0:
        raise ReplayFormatError("Unsupported SkillReplay outer header.")
    version = struct.unpack_from("<f", data, 9)[0]
    if not any(abs(version - supported) < .0001 for supported in (1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7)):
        raise ReplayFormatError(f"Unsupported SkillReplay version {version}.")
    header_end = 18 + struct.unpack_from("<I", data, 14)[0]
    if not 18 <= header_end < len(data) - 8:
        raise ReplayFormatError("SkillReplay metadata length is invalid.")
    header_duration = struct.unpack_from("<I", data, 58)[0] if header_end >= 62 and data[57] == 7 else None
    reader = _Reader(data)
    reader.pos = header_end
    blocks = []
    decoded_bytes = 0
    for _ in range(2):
        length = reader.u32()
        block = _inflate(reader.take(length), max_decoded_bytes - decoded_bytes)
        blocks.append(block)
        decoded_bytes += len(block)
    if reader.pos != len(data):
        raise ReplayFormatError("Unsupported extra blocks after SkillReplay rendering data.")
    commands, strings, presence = _dictionary(blocks[1], version)
    templates = {key: _draws(value) for key, value in commands.items()}
    frames = []
    references = Counter()
    frame_reader = _Reader(blocks[0])
    last_tick = 0
    state_kinds = set()
    shader_draws = 0
    image_draws = 0
    extended_draws = 0
    while frame_reader.pos < len(blocks[0]):
        tick, command_bytes = frame_reader.u32(), frame_reader.u32()
        if tick < last_tick or command_bytes % 4 or command_bytes > 4 * 50_000:
            raise ReplayFormatError("Replay tick order or command-index alignment is invalid.")
        last_tick = tick
        ids = tuple(value[0] for value in struct.iter_unpack("<I", frame_reader.take(command_bytes)))
        position_bytes = frame_reader.u32()
        if position_bytes % 4 or position_bytes > 4 * 50_000:
            raise ReplayFormatError("Replay coordinate buffer is not aligned to signed x/y pairs.")
        positions = tuple(struct.iter_unpack("<hh", frame_reader.take(position_bytes)))
        consumed = 0
        layers = []
        clip_events = []
        for command_position, key in enumerate(ids):
            if key not in commands:
                raise ReplayFormatError(f"Replay frame references missing command ID {key}.")
            references[key] += 1
            value = commands[key]
            if len(value) == 12 and struct.unpack_from("<I", value)[0] == 2:
                clip_events.append((command_position, struct.unpack_from("<4h", value, 4)))
            for draw in templates[key] or ():
                if consumed >= len(positions) or draw.string_id >= len(strings):
                    raise ReplayFormatError("Replay draw/coordinate/resource reference mismatch.")
                path = strings[draw.string_id].replace("\\", "/").lower()
                if not path.endswith(".img"):
                    raise ReplayFormatError("Replay image instruction references a non-IMG string.")
                x, y = positions[consumed]
                consumed += 1
                color = draw.argb
                rgba = ((color >> 16) & 255, (color >> 8) & 255, color & 255, (color >> 24) & 255)
                layers.append(ReplayLayer(path, draw.image_index, x, y, draw.origin_x, draw.origin_y,
                    draw.scale_x, draw.scale_y, draw.rotation, rgba, draw.blend, _role(path), key,
                    draw.states, draw.shader, draw.flags, draw.opcode, draw.source_payload))
                state_kinds.update(draw.states)
                shader_draws += bool(draw.shader)
                extended_draws += len(draw.source_payload) != 39
                image_draws += 1
                if image_draws > 1_000_000:
                    raise ReplayFormatError("Replay exceeds the total image-instruction limit.")
        if consumed != len(positions):
            raise ReplayFormatError(f"Replay frame at tick {tick}: {len(positions)} positions but {consumed} supported image instructions; no partial sequence was emitted.")
        frames.append(ReplayFrame(tick, None, tuple(layers), ids, tuple(clip_events), positions))
        if len(frames) > 25_000:
            raise ReplayFormatError("Replay exceeds the rendered-frame limit.")
    if not frames:
        raise ReplayFormatError("Replay has no rendered frames.")
    duration = header_duration if header_duration is not None else frames[-1].tick
    if duration < frames[-1].tick:
        raise ReplayFormatError("Replay header duration precedes its last frame.")
    frames = tuple(ReplayFrame(frame.tick, (frames[i + 1].tick if i + 1 < len(frames) else duration) - frame.tick,
                               frame.layers, frame.command_ids, frame.clip_events, frame.source_positions) for i, frame in enumerate(frames))
    unknown = tuple(UnknownCommand(key, len(commands[key]), struct.unpack_from("<I", commands[key])[0], count, commands[key])
                    for key, count in sorted(references.items()) if templates[key] is None)
    clip_counts = Counter()
    for key, count in references.items():
        value = commands[key]
        if len(value) == 12 and struct.unpack_from("<I", value)[0] == 2:
            clip_counts[struct.unpack_from("<4h", value, 4)] += count
    clips = tuple(clip_counts.most_common())
    # This is an explicit recorded clipping rectangle, selected by frequency.
    # It bounds the preview; individual clipping state changes remain available
    # in recorded_clip_rects and are not claimed to have been fully simulated.
    viewport = next((rect for rect, _ in clips if rect[0] == rect[1] == 0 and rect[2] > 64 and rect[3] > 64), None)
    warnings = ["Client SkillReplay recording; this is a recorded rendering sequence, not an ANI state-machine reconstruction.",
                "Recorded tick values and order are preserved; their unit has not been independently established as milliseconds.",
                "Coordinates retain the image-canvas top-left P and image origins retain the local transform pivot O; the screen pivot is P + O, with cropped pixels transformed relative to O."]
    if unknown:
        warnings.append(f"{len(unknown)} referenced command definitions (text, sound, clipping or other states) are not simulated; their IDs, opcodes and bytes remain available.")
    if clips:
        warnings.append("Recorded clipping changes retain their original positions in each frame's command stream; viewport is only the most frequent full-origin clip, and does not imply that per-layer clipping was rendered.")
    if state_kinds:
        warnings.append("Rendering property stacks are retained; property interpretation requires renderer support.")
    if shader_draws:
        warnings.append("Source shader instructions are retained on image layers; shader visual effects are not reproduced by this parser.")
    if extended_draws:
        warnings.append("Extended source image-instruction bytes are retained; their additional rendering parameters are not simulated by this parser.")
    return SkillReplay(source_path, version, frames, strings, duration, unknown, tuple(warnings),
                       header_duration_ticks=header_duration, viewport=viewport, recorded_clip_rects=clips,
                       command_payloads=tuple(commands.items()), string_presence=presence)


def load_replay(path: str | Path, *, max_decoded_bytes: int = 128 * 1024 * 1024) -> SkillReplay:
    path = Path(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ReplayFormatError("Replay exceeds the input-size limit.")
    with path.open("rb") as stream:
        return parse_replay(stream.read(), str(path), max_decoded_bytes=max_decoded_bytes)
