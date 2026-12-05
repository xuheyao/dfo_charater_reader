"""Bounded, lazy IMG v1/v2/v4/v5/v6 decoding to Pillow RGBA images.

SPDX-License-Identifier: GPL-3.0-only
Format reference: HsOjo/PyDnfEx (Copyright 2021 hsojo, GPL-3.0).
New read-only parser, bounded decompression and LRU implementation, 2026-11-30.
See research/npk-format.md for provenance and supported variants.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from io import BytesIO
import struct
from threading import RLock
from typing import Callable
import zlib

from PIL import Image

FMT_ARGB1555 = 14
FMT_ARGB4444 = 15
FMT_ARGB8888 = 16
FMT_LINK = 17
FMT_DXT1, FMT_DXT3, FMT_DXT5 = 18, 19, 20
COMP_RAW, COMP_ZLIB, COMP_ATLAS = 5, 6, 7
MAX_FRAMES = 200_000
MAX_DIMENSION = 16_384
MAX_PIXELS = 64 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = MAX_PIXELS * 4 + 256
FORMAT_NAMES = {14: "ARGB1555", 15: "ARGB4444", 16: "ARGB8888", 17: "LINK",
                18: "DXT1", 19: "DXT3", 20: "DXT5"}


class ImgError(ValueError):
    """IMG structure or pixel data is invalid or exceeds a resource limit."""


class UnsupportedImgError(ImgError):
    """A recognized IMG feature has not been implemented."""


@dataclass(frozen=True, slots=True)
class FrameInfo:
    index: int
    format: int
    compression: int = 0
    width: int = 0
    height: int = 0
    x: int = 0
    y: int = 0
    canvas_width: int = 0
    canvas_height: int = 0
    stored_size: int = 0
    data_offset: int = 0
    linked_to: int | None = None
    sprite_index: int | None = None
    crop: tuple[int, int, int, int] | None = None
    rotation: int = 0

    @property
    def format_name(self) -> str:
        return FORMAT_NAMES.get(self.format, str(self.format))

    @property
    def w(self) -> int:
        return self.width

    @property
    def h(self) -> int:
        return self.height

    @property
    def mw(self) -> int:
        return self.canvas_width

    @property
    def mh(self) -> int:
        return self.canvas_height


@dataclass(frozen=True, slots=True)
class DecodedFrame:
    image: Image.Image
    x: int
    y: int
    canvas_width: int
    canvas_height: int
    index: int
    linked_to: int | None = None
    source_index: int | None = None
    palette_index: int = 0

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height

    def to_canvas(self) -> Image.Image:
        """Place the crop at its original position; negative offsets are clipped."""
        w, h = max(1, self.canvas_width), max(1, self.canvas_height)
        _check_dimensions(w, h)
        canvas = Image.new("RGBA", (w, h))
        canvas.paste(self.image, (self.x, self.y))
        return canvas


@dataclass(frozen=True, slots=True)
class _Sprite:
    format: int
    index: int
    stored_size: int
    raw_size: int
    width: int
    height: int
    data_offset: int = 0


class _Cursor:
    """A 64 KiB read window avoids one network request per metadata integer."""

    def __init__(self, owner: ImgImage):
        self.owner = owner
        self.pos = 0
        self.start = 0
        self.window = b""

    def read(self, count: int) -> bytes:
        if count < 0 or self.pos + count > self.owner.length:
            raise ImgError(f"Truncated IMG metadata at byte {self.pos}")
        end = self.pos + count
        if not (self.start <= self.pos and end <= self.start + len(self.window)):
            self.start = self.pos
            self.window = self.owner._read(self.pos, min(max(65_536, count), self.owner.length - self.pos))
        result = self.window[self.pos - self.start:end - self.start]
        self.pos = end
        return result

    def unpack(self, fmt: str) -> tuple:
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))


def _check_dimensions(width: int, height: int) -> None:
    if width < 0 or height < 0 or width > MAX_DIMENSION or height > MAX_DIMENSION:
        raise ImgError(f"Invalid or excessive image dimensions: {width} × {height}")
    if width * height > MAX_PIXELS:
        raise ImgError(f"Image exceeds {MAX_PIXELS:,} pixels")


def _inflate(payload: bytes, limit: int, *, expected: int | None = None) -> bytes:
    """Bound expansion, including DNF's occasional rotated zlib header variant."""
    if limit < 0 or limit > MAX_DECOMPRESSED_BYTES:
        raise ImgError("Invalid decompressed image size")
    candidates = [payload]
    if payload and payload[0] != 0x78:
        # Some client payloads move the zlib header to the end of the block.
        # Try only the final few header candidates, never unbounded scanning.
        positions = [i for i in range(max(0, len(payload) - 16), len(payload) - 1)
                     if payload[i] == 0x78]
        for pos in reversed(positions):
            candidates.extend((payload[pos:] + payload, payload[pos:pos + 2] + payload))
    last_error = "invalid zlib stream"
    for candidate in candidates:
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(candidate, limit + 1)
            if len(raw) > limit or decoder.unconsumed_tail:
                last_error = "zlib image exceeds its declared size"
                continue
            if not decoder.eof:
                last_error = "truncated zlib image"
                continue
            if expected is not None and len(raw) != expected:
                last_error = f"image size mismatch: expected {expected}, found {len(raw)}"
                continue
            return raw
        except zlib.error as exc:
            last_error = str(exc)
    raise ImgError(f"Cannot decompress IMG payload: {last_error}")


def _raw_image(payload: bytes, fmt: int, width: int, height: int) -> Image.Image:
    _check_dimensions(width, height)
    pixels = width * height
    if pixels == 0:
        return Image.new("RGBA", (width, height))
    if fmt == FMT_ARGB8888:
        expected = pixels * 4
        if len(payload) != expected:
            raise ImgError(f"BGRA image size mismatch: {len(payload)} != {expected}")
        return Image.frombytes("RGBA", (width, height), payload, "raw", "BGRA")
    if fmt in (FMT_ARGB1555, FMT_ARGB4444):
        if len(payload) != pixels * 2:
            raise ImgError("16-bit IMG pixel size mismatch")
        rgba = bytearray(pixels * 4)
        for i, (value,) in enumerate(struct.iter_unpack("<H", payload)):
            if fmt == FMT_ARGB1555:
                r, g, b = (value >> 10) & 31, (value >> 5) & 31, value & 31
                color = ((r << 3) | (r >> 2), (g << 3) | (g >> 2), (b << 3) | (b >> 2),
                         255 if value & 0x8000 else 0)
            else:
                color = (((value >> 8) & 15) * 17, ((value >> 4) & 15) * 17,
                         (value & 15) * 17, ((value >> 12) & 15) * 17)
            rgba[i * 4:i * 4 + 4] = bytes(color)
        return Image.frombytes("RGBA", (width, height), bytes(rgba))
    if fmt in (FMT_DXT1, FMT_DXT3, FMT_DXT5):
        # DDS stores a complete header in v5 atlases; allow bare BC blocks too.
        if payload.startswith(b"DDS "):
            try:
                with Image.open(BytesIO(payload)) as source:
                    _check_dimensions(source.width, source.height)
                    if source.size != (width, height):
                        raise ImgError("DDS atlas header dimensions disagree with IMG")
                    return source.convert("RGBA")
            except (OSError, ValueError) as exc:
                raise ImgError(f"Cannot decode DDS texture: {exc}") from exc
        block_size = 8 if fmt == FMT_DXT1 else 16
        expected = ((width + 3) // 4) * ((height + 3) // 4) * block_size
        if len(payload) != expected:
            raise ImgError("DXT block data size mismatch")
        fourcc = {FMT_DXT1: b"DXT1", FMT_DXT3: b"DXT3", FMT_DXT5: b"DXT5"}[fmt]
        header = bytearray(128)
        header[:4] = b"DDS "
        struct.pack_into("<7I", header, 4, 124, 0x00081007, height, width, expected, 0, 0)
        struct.pack_into("<II4s", header, 76, 32, 4, fourcc)
        struct.pack_into("<I", header, 108, 0x1000)
        return _raw_image(bytes(header) + payload, fmt, width, height)
    raise UnsupportedImgError(f"Unsupported pixel format {fmt}")


class ImgImage:
    """Parse IMG metadata once and lazily read/decode selected frames.

    ``data`` may be bytes or a ``read(offset, length)`` callback with ``length``.
    ``frames`` preserves each original table row, including links. ``frame_info``
    resolves links when metadata for display/composition is needed. Palette 0 is
    the default for v6; callers may select another with ``get_frame(i, palette)``.
    Decoded frames and texture atlases share a bounded LRU byte budget.
    """

    def __init__(self, data: bytes | Callable[[int, int], bytes], *, length: int | None = None,
                 name: str = "", cache_bytes: int = 64 * 1024 * 1024):
        self.name = name
        if isinstance(data, (bytes, bytearray, memoryview)):
            source = bytes(data)
            self.length = len(source)
            self._reader = lambda offset, size: source[offset:offset + size]
        else:
            if length is None or length < 0:
                raise TypeError("A range reader requires the IMG byte length")
            self.length = length
            self._reader = data
        self._cache_limit = max(0, cache_bytes)
        self._cache: OrderedDict[tuple, Image.Image] = OrderedDict()
        self._cache_size = 0
        self._lock = RLock()
        self.palettes: list[bytes] = []
        self.sprites: list[_Sprite] = []
        self.frames: list[FrameInfo] = []
        self._parse()

    def _read(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset > self.length or length > self.length - offset:
            raise ImgError(f"Read exceeds IMG bounds ({offset}, {length}, length={self.length})")
        result = self._reader(offset, length)
        if len(result) != length:
            raise ImgError("IMG source was truncated while reading")
        return result

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def palette_count(self) -> int:
        return len(self.palettes)

    def _palette(self, cursor: _Cursor) -> bytes:
        count, = cursor.unpack("<i")
        if not 0 <= count <= 256:
            raise ImgError(f"Invalid IMG palette color count: {count}")
        return cursor.read(count * 4)

    def _frame(self, cursor: _Cursor, index: int) -> FrameInfo:
        fmt, = cursor.unpack("<i")
        if fmt == FMT_LINK:
            link, = cursor.unpack("<i")
            if not 0 <= link < self._declared_count:
                raise ImgError(f"IMG frame {index} links outside the frame table: {link}")
            return FrameInfo(index, fmt, linked_to=link)
        if fmt not in FORMAT_NAMES:
            raise UnsupportedImgError(f"Unsupported IMG pixel format: {fmt} (frame {index})")
        compression, w, h, size, x, y, mw, mh = cursor.unpack("<8i")
        _check_dimensions(w, h)
        if mw < 0 or mh < 0 or mw > 65_536 or mh > 65_536:
            raise ImgError(f"Invalid original canvas dimensions: {mw} × {mh}")
        if size < 0 or size > self.length:
            raise ImgError(f"Invalid stored frame length {size}")
        if compression not in (COMP_RAW, COMP_ZLIB, COMP_ATLAS):
            raise UnsupportedImgError(f"Unsupported IMG compression {compression} (frame {index})")
        if compression == COMP_RAW and self.version in (1, 2):
            if fmt in (FMT_DXT1, FMT_DXT3, FMT_DXT5):
                size = ((w + 3) // 4) * ((h + 3) // 4) * (8 if fmt == FMT_DXT1 else 16)
            else:
                size = w * h * (4 if fmt == FMT_ARGB8888 else 2)
        sprite, crop, rotation = None, None, 0
        if compression == COMP_ATLAS:
            if self.version != 5:
                raise UnsupportedImgError("Atlas frames require IMG version 5")
            _keep, sprite, left, top, right, bottom, rotation = cursor.unpack("<7i")
            crop = left, top, right, bottom
            if not 0 <= sprite < len(self.sprites):
                raise ImgError(f"Invalid texture atlas index {sprite}")
            atlas = self.sprites[sprite]
            if not (0 <= left <= right <= atlas.width and 0 <= top <= bottom <= atlas.height):
                raise ImgError(f"Frame {index} crop falls outside the texture atlas")
            if rotation not in (0, 1):
                raise UnsupportedImgError(f"Unsupported atlas rotation {rotation}")
        return FrameInfo(index, fmt, compression, w, h, x, y, mw, mh, size,
                         sprite_index=sprite, crop=crop, rotation=rotation)

    def _parse(self) -> None:
        cursor = _Cursor(self)
        header = cursor.read(32)
        if header.startswith(b"Neople Img File\x00"):
            table_size, self.keep, self.version, self._declared_count = struct.unpack_from("<4i", header, 16)
        elif header.startswith(b"Neople Image File\x00"):
            self.keep, self.version, self._declared_count = struct.unpack_from("<3i", header, 20)
            table_size = 0
        else:
            raise ImgError("Not a Neople IMG file")
        if self.version not in (1, 2, 4, 5, 6):
            raise UnsupportedImgError(f"IMG version {self.version} is not supported")
        if not 0 <= self._declared_count <= MAX_FRAMES:
            raise ImgError(f"Invalid frame count: {self._declared_count}")
        if table_size < 0 or table_size > self.length:
            raise ImgError("Invalid IMG frame table size")
        if self.version == 5:
            sprite_count, _declared_size = cursor.unpack("<2i")
            if not 0 <= sprite_count <= MAX_FRAMES:
                raise ImgError(f"Invalid atlas count: {sprite_count}")
            self.palettes.append(self._palette(cursor))
            for _ in range(sprite_count):
                _keep, fmt, index, size, raw_size, w, h = cursor.unpack("<7i")
                _check_dimensions(w, h)
                if fmt not in FORMAT_NAMES or fmt == FMT_LINK:
                    raise UnsupportedImgError(f"Unsupported atlas pixel format {fmt}")
                if not 0 <= size <= self.length or not 0 <= raw_size <= MAX_DECOMPRESSED_BYTES:
                    raise ImgError("Invalid atlas data length")
                self.sprites.append(_Sprite(fmt, index, size, raw_size, w, h))
        elif self.version == 4:
            self.palettes.append(self._palette(cursor))
        elif self.version == 6:
            count, = cursor.unpack("<i")
            if not 0 <= count <= 4096:
                raise ImgError(f"Invalid number of IMG palettes: {count}")
            self.palettes = [self._palette(cursor) for _ in range(count)]
        for index in range(self._declared_count):
            frame = self._frame(cursor, index)
            if self.version == 1 and frame.linked_to is None:
                frame = replace(frame, data_offset=cursor.pos)
                if frame.stored_size > self.length - cursor.pos:
                    raise ImgError(f"Truncated interleaved IMG frame {index}")
                cursor.pos += frame.stored_size
            self.frames.append(frame)
        if self.version == 1:
            return
        data_offset = table_size + 32 if self.version == 2 else cursor.pos
        if data_offset < cursor.pos or data_offset > self.length:
            raise ImgError("IMG frame data overlaps or exceeds its metadata table")
        for i, sprite in enumerate(self.sprites):
            if sprite.stored_size > self.length - data_offset:
                raise ImgError(f"Truncated IMG atlas {i}")
            self.sprites[i] = replace(sprite, data_offset=data_offset)
            data_offset += sprite.stored_size
        for i, frame in enumerate(self.frames):
            if frame.linked_to is not None or frame.compression == COMP_ATLAS:
                continue
            if frame.stored_size > self.length - data_offset:
                raise ImgError(f"Truncated IMG pixel data for frame {i}")
            self.frames[i] = replace(frame, data_offset=data_offset)
            data_offset += frame.stored_size

    def _resolve(self, index: int) -> tuple[FrameInfo, int | None]:
        if not isinstance(index, int) or not 0 <= index < self.frame_count:
            raise IndexError(f"IMG frame index outside 0..{self.frame_count - 1}: {index}")
        immediate = self.frames[index].linked_to
        visited: set[int] = set()
        current = index
        while self.frames[current].linked_to is not None:
            if current in visited:
                raise ImgError(f"Cyclic IMG frame link at frame {current}")
            visited.add(current)
            current = self.frames[current].linked_to  # type: ignore[assignment]
        return self.frames[current], immediate

    def frame_info(self, index: int, *, resolve_links: bool = True) -> FrameInfo:
        if resolve_links:
            target, link = self._resolve(index)
            return replace(target, index=index, linked_to=link)
        if not 0 <= index < self.frame_count:
            raise IndexError(index)
        return self.frames[index]

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._cache_size = 0

    def _cached(self, key: tuple, builder: Callable[[], Image.Image]) -> Image.Image:
        if key in self._cache:
            result = self._cache.pop(key)
            self._cache[key] = result
            return result
        result = builder()
        cost = result.width * result.height * 4
        if 0 < cost <= self._cache_limit:
            while self._cache and self._cache_size + cost > self._cache_limit:
                _, old = self._cache.popitem(last=False)
                self._cache_size -= old.width * old.height * 4
            self._cache[key] = result
            self._cache_size += cost
        return result

    def _atlas(self, index: int) -> Image.Image:
        def decode() -> Image.Image:
            sprite = self.sprites[index]
            payload = self._read(sprite.data_offset, sprite.stored_size)
            raw = _inflate(payload, sprite.raw_size, expected=sprite.raw_size)
            return _raw_image(raw, sprite.format, sprite.width, sprite.height)
        return self._cached(("atlas", index), decode)

    def _decode_frame(self, frame: FrameInfo, palette_index: int) -> Image.Image:
        if frame.compression == COMP_ATLAS:
            assert frame.sprite_index is not None and frame.crop is not None
            result = self._atlas(frame.sprite_index).crop(frame.crop)
            if frame.rotation:
                result = result.transpose(Image.Transpose.ROTATE_90)
            if result.size != (frame.width, frame.height):
                raise ImgError(f"Atlas crop size disagrees with frame {frame.index} dimensions")
            return result
        payload = self._read(frame.data_offset, frame.stored_size)
        pixels = frame.width * frame.height
        if pixels == 0 and not payload:
            return Image.new("RGBA", (frame.width, frame.height))
        palette = self.palettes[palette_index] if self.palettes else b""
        indexed = bool(palette) and self.version in (4, 5, 6) and frame.compression == COMP_ZLIB
        if frame.compression == COMP_ZLIB:
            if indexed:
                payload = _inflate(payload, pixels, expected=pixels)
            else:
                expected = pixels * (4 if frame.format == FMT_ARGB8888 else 2)
                if frame.format in (FMT_DXT1, FMT_DXT3, FMT_DXT5):
                    expected = ((frame.width + 3) // 4) * ((frame.height + 3) // 4) * (8 if frame.format == FMT_DXT1 else 16)
                payload = _inflate(payload, expected + 128)
        if indexed:
            if not pixels:
                return Image.new("RGBA", (frame.width, frame.height))
            color_count = len(palette) // 4
            if payload and max(payload) >= color_count:
                raise ImgError(f"Palette index exceeds {color_count} colors")
            # Pillow's native palette conversion preserves all 256 alpha levels.
            image = Image.frombytes("P", (frame.width, frame.height), payload)
            image.putpalette(palette + b"\x00" * (1024 - len(palette)), rawmode="RGBA")
            return image.convert("RGBA")
        return _raw_image(payload, frame.format, frame.width, frame.height)

    def get_frame(self, index: int, palette_index: int = 0) -> DecodedFrame:
        with self._lock:
            target, linked_to = self._resolve(index)
            if not isinstance(palette_index, int) or palette_index < 0 or palette_index >= max(1, self.palette_count):
                raise IndexError(f"Palette index out of range: {palette_index}")
            image = self._cached(("frame", target.index, palette_index),
                                 lambda: self._decode_frame(target, palette_index))
            return DecodedFrame(image.copy(), target.x, target.y, target.canvas_width,
                                target.canvas_height, index, linked_to, target.index, palette_index)
