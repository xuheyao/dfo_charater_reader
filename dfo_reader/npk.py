"""Read-only, range-based Neople NPK archive indexing.

SPDX-License-Identifier: GPL-3.0-only
Format reference: HsOjo/PyDnfEx (Copyright 2021 hsojo, GPL-3.0).
This is a new bounded, read-only implementation; see research/npk-format.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import struct
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .image_decode import ImgImage

NPK_MAGIC = b"NeoplePack_Bill\x00"
NPK_NAME_KEY = b"puchikon@neople dungeon and fighter " + b"DNF" * 73 + b"\x00"
ENTRY_SIZE = 264
MAX_ENTRIES = 1_000_000


class NpkError(ValueError):
    """An archive is invalid, truncated, or has unsafe entry bounds."""


@dataclass(frozen=True, slots=True)
class ImageEntry:
    name: str
    offset: int
    length: int
    index: int = 0

    @property
    def size(self) -> int:
        return self.length


def decode_name(field: bytes) -> str:
    """Decode a 256-byte NPK filename without discarding undecodable bytes."""
    if len(field) != 256:
        raise NpkError("NPK filename field must contain 256 bytes")
    # A small number of older, third-party NPKs have plain name fields.
    if field.startswith((b"sprite/", b"sprite\\", b"sound/")):
        raw = field.split(b"\x00", 1)[0]
    else:
        raw = bytes(c ^ key for c, key in zip(field, NPK_NAME_KEY)).split(b"\x00", 1)[0]
    for encoding in ("utf-8", "cp949", "gb18030"):
        try:
            return raw.decode(encoding).replace("\\", "/")
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1").replace("\\", "/")


class NpkArchive:
    """Index an NPK; IMG payloads are read only when requested.

    Opening an archive reads its 20-byte header and its fixed-width entry table.
    Each subsequent read opens the source in ``rb`` mode. No archive handle is
    shared across UI worker threads, and no file is modified or extracted.
    """

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self.file_size = self.path.stat().st_size
        with self.path.open("rb") as stream:
            header = stream.read(20)
            if len(header) != 20 or header[:16] != NPK_MAGIC:
                raise NpkError(f"Not a NeoplePack_Bill NPK: {self.path.name}")
            count = struct.unpack_from("<I", header, 16)[0]
            table_end = 20 + count * ENTRY_SIZE
            if count > MAX_ENTRIES or table_end > self.file_size:
                raise NpkError(f"Invalid NPK entry count or truncated table: {count}")
            table = stream.read(count * ENTRY_SIZE)
        if len(table) != count * ENTRY_SIZE:
            raise NpkError("NPK table was truncated while reading")
        entries = []
        by_name: dict[str, ImageEntry] = {}
        for index in range(count):
            start = index * ENTRY_SIZE
            offset, length = struct.unpack_from("<II", table, start)
            if offset < table_end or offset > self.file_size or length > self.file_size - offset:
                raise NpkError(f"NPK entry {index} has invalid bounds ({offset}, {length})")
            name = decode_name(table[start + 8:start + ENTRY_SIZE])
            entry = ImageEntry(name, offset, length, index)
            entries.append(entry)
            # Preserve duplicate table rows; name lookup deterministically uses first.
            by_name.setdefault(name.casefold(), entry)
        self.entries: list[ImageEntry] = entries
        self._by_name = by_name
        self.entries_by_name: dict[str, ImageEntry] = {}
        for item in entries:
            self.entries_by_name.setdefault(item.name, item)

    def entry(self, value: str | int | ImageEntry) -> ImageEntry:
        if isinstance(value, ImageEntry):
            if not (0 <= value.index < len(self.entries)) or self.entries[value.index] != value:
                raise KeyError("Entry does not belong to this NPK archive")
            return value
        if isinstance(value, int):
            if value < 0 or value >= len(self.entries):
                raise IndexError(value)
            return self.entries[value]
        try:
            return self._by_name[value.replace("\\", "/").casefold()]
        except KeyError:
            raise KeyError(f"IMG entry was not found: {value}") from None

    def read_range(self, entry: str | int | ImageEntry, offset: int, length: int) -> bytes:
        item = self.entry(entry)
        if offset < 0 or length < 0 or offset > item.length or length > item.length - offset:
            raise NpkError(f"Read exceeds IMG entry bounds: {item.name}")
        with self.path.open("rb") as stream:
            stream.seek(item.offset + offset)
            data = stream.read(length)
        if len(data) != length:
            raise NpkError(f"IMG entry is truncated: {item.name}")
        return data

    def image(self, value: str | int | ImageEntry, *, cache_bytes: int = 64 * 1024 * 1024) -> ImgImage:
        from .image_decode import ImgImage
        item = self.entry(value)
        return ImgImage(lambda offset, length: self.read_range(item, offset, length),
                        length=item.length, name=item.name, cache_bytes=cache_bytes)

    def close(self) -> None:
        """Compatibility with context-managed readers; no handles are retained."""

    def __enter__(self) -> NpkArchive:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __len__(self) -> int:
        return len(self.entries)
