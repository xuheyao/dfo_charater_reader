"""Read-only readers for the documented UUID-header PVF and extracted scripts.

The current official DFO container is deliberately rejected when its header does
not match the documented format. No bytes are guessed and no game file is opened
for writing. Format reference: NeroBlackstone/dfo-npk-extractor-bun (MIT),
docs/pvf-format.md. See research/pvf-format.md for evidence and attribution.
"""
from __future__ import annotations

from array import array
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import threading
from typing import Iterable, Protocol
import zlib


class PvfFormatError(ValueError):
    """The file cannot be safely interpreted as a supported PVF variant."""


class ScriptFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PvfEntry:
    number: int
    path: str
    size: int
    crc32: int
    offset: int


@dataclass(frozen=True, slots=True)
class ScriptToken:
    type: int
    value: int | float | str
    raw: int | float | str | None = None


class ScriptSource(Protocol):
    def paths(self, suffix: str | None = None) -> tuple[str, ...]: ...
    def get_bytes(self, path: str) -> bytes: ...
    def get_text(self, path: str) -> str: ...
    def tokens(self, path: str, resolve_links: bool = True) -> tuple[ScriptToken, ...]: ...
    def __contains__(self, path: str) -> bool: ...


def normalize_path(path: str) -> str:
    value = str(path).replace("\\", "/").strip().strip("`\"'").lower()
    while value.startswith("./"):
        value = value[2:]
    parts = PurePosixPath(value).parts
    if not value or value.startswith("/") or any(p == ".." for p in parts) or ":" in value:
        raise ValueError(f"Unsafe script path: {path!r}")
    return "/".join(parts)


def decode_text(data: bytes, encoding: str = "utf-8") -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig")
    for enc in dict.fromkeys((encoding, "utf-8", "cp949", "cp950")):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode(encoding, errors="replace")


def decrypt_words(data: bytes, crc32: int) -> bytes:
    """PVF little-endian words: ROR32(cipher ^ crc ^ 0x81A79011, 6)."""
    # Some existing writers leave the final 1–3 directory bytes unchanged.
    # Full file payloads are still read at their four-byte padded size.
    aligned_size = len(data) & ~3
    tail = data[aligned_size:]
    data = data[:aligned_size]
    key = (crc32 ^ 0x81A79011) & 0xFFFFFFFF
    # NumPy is optional. The fallback is bounded to the requested entry/index.
    try:
        import numpy as np
    except ImportError:
        words = array("I")
        words.frombytes(data)
        if sys.byteorder != "little":
            words.byteswap()
        for i, word in enumerate(words):
            value = word ^ key
            words[i] = ((value >> 6) | (value << 26)) & 0xFFFFFFFF
        if sys.byteorder != "little":
            words.byteswap()
        return words.tobytes() + tail
    words = np.frombuffer(data, dtype="<u4") ^ np.uint32(key)
    return ((words >> np.uint32(6)) | (words << np.uint32(26))).astype("<u4", copy=False).tobytes() + tail


_TEXT_TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)|(?P<section>\[[^\]\r\n]+\])"
    r"|`(?P<backtick>[^`]*)`|\"(?P<quoted>(?:\\.|[^\"\\])*)\""
    r"|(?P<number>[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)"
    r"|(?P<word>[^\s]+)"
)


def tokenize_text(text: str) -> tuple[ScriptToken, ...]:
    result = []
    for match in _TEXT_TOKEN.finditer(text.lstrip("\ufeff")):
        kind = match.lastgroup
        value = match.group(kind)
        if kind == "comment" or (kind == "word" and value.startswith("#")):
            continue
        if kind == "section":
            result.append(ScriptToken(5, value))
        elif kind in ("backtick", "quoted"):
            result.append(ScriptToken(7, value))
        elif kind == "number":
            is_float = any(c in value.lower() for c in ".e")
            result.append(ScriptToken(4 if is_float else 2, float(value) if is_float else int(value)))
        else:
            result.append(ScriptToken(7, value))
    return tuple(result)


def token_sections(tokens: Iterable[ScriptToken]) -> list[tuple[str, tuple[ScriptToken, ...]]]:
    """Flat source-order sections; closing tags are retained, never inferred."""
    result = []
    name = ""
    values = []
    for token in tokens:
        if token.type == 5:
            if name or values:
                result.append((name, tuple(values)))
            name = str(token.value).strip("[]").strip().lower()
            values = []
        else:
            values.append(token)
    if name or values:
        result.append((name, tuple(values)))
    return result


def list_entries(tokens: Iterable[ScriptToken]) -> tuple[tuple[int, str], ...]:
    result = []
    pending = None
    for token in tokens:
        if token.type in (2, 3) and isinstance(token.value, int):
            pending = token.value
        elif token.type in (6, 7, 8, 10) and isinstance(token.value, str) and pending is not None:
            result.append((pending, token.value))
            pending = None
    return tuple(result)


class _SourceMixin:
    encoding: str

    def get_text(self, path: str) -> str:
        data = self.get_bytes(path)
        if not data.startswith(b"\xb0\xd0"):
            return decode_text(data, self.encoding)
        lines = ["#PVF_File"]
        for token in self.tokens(path):
            if token.type == 5:
                lines.extend(("", str(token.value)))
            elif token.type in (2, 3, 4):
                lines.append(str(token.value))
            else:
                lines.append("`" + str(token.value) + "`")
        return "\n".join(lines)


class PvfArchive(_SourceMixin):
    """A bounded index plus on-demand reads. No extraction or write operations."""

    def __init__(self, path: str | Path, *, encoding: str = "utf-8", verify_crc: bool = False,
                 max_index_bytes: int = 256 * 1024 * 1024, cache_bytes: int = 32 * 1024 * 1024):
        self.path = Path(path)
        self.encoding = encoding
        self.verify_crc = verify_crc
        self._lock = threading.RLock()
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._cache_size = 0
        self._cache_limit = cache_bytes
        self._strings: bytes | None = None
        self._string_count = 0
        self._link_paths: dict[int, str] | None = None
        self._link_tables: dict[int, dict[str, str]] = {}
        size = self.path.stat().st_size
        with self.path.open("rb") as stream:
            prefix = stream.read(160)
            if len(prefix) < 56:
                raise PvfFormatError(f"PVF is truncated: {size} bytes.")
            uuid_length = struct.unpack_from("<I", prefix)[0]
            if uuid_length != 36:
                self._unsupported_header(prefix, size)
            header_size = 20 + uuid_length
            header = prefix[:header_size]
            self.uuid = header[4:4 + uuid_length].decode("ascii", errors="replace")
            self.version, tree_size, checksum, count = struct.unpack_from("<4I", header, 4 + uuid_length)
            if not 0 < count <= 3_000_000 or tree_size < count * 20:
                raise PvfFormatError("Invalid PVF directory count, length, or alignment.")
            if tree_size > max_index_bytes or header_size + tree_size > size:
                raise PvfFormatError("PVF directory lies outside the file or exceeds the configured index limit.")
            stream.seek(header_size)
            tree = decrypt_words(stream.read(tree_size), checksum)
        if verify_crc and zlib.crc32(tree, count) != checksum:
            raise PvfFormatError("PVF directory CRC32 does not match; archive variant may be unsupported.")
        self.data_offset = header_size + tree_size
        entries: dict[str, PvfEntry] = {}
        position = 0
        for index in range(count):
            if position + 8 > len(tree):
                raise PvfFormatError(f"Truncated PVF directory at entry {index}.")
            number, length = struct.unpack_from("<2I", tree, position)
            position += 8
            if not 0 < length <= 4096 or position + length + 12 > len(tree):
                raise PvfFormatError(f"Invalid path length in PVF directory entry {index}.")
            raw_path = tree[position:position + length].rstrip(b"\0")
            position += length
            try:
                name = normalize_path(decode_text(raw_path, encoding))
            except ValueError as error:
                raise PvfFormatError(f"Unsafe directory entry {index}.") from error
            file_size, file_crc, relative = struct.unpack_from("<3I", tree, position)
            position += 12
            absolute = self.data_offset + relative
            if absolute + ((file_size + 3) & ~3) > size:
                raise PvfFormatError(f"Entry {name!r} points outside the PVF.")
            if name in entries:
                raise PvfFormatError(f"Duplicate normalized path in PVF: {name}")
            entries[name] = PvfEntry(number, name, file_size, file_crc, absolute)
        self.entries = entries
        self.header_info = {"format": "uuid-pvf", "uuid": self.uuid, "version": self.version,
                            "file_count": count, "directory_bytes": tree_size, "size": size}

    def _unsupported_header(self, prefix: bytes, size: int) -> None:
        sample = prefix[:16].hex(" ")
        raise PvfFormatError(
            f"Unsupported Script.pvf format: expected UUID-header PVF starting 24 00 00 00; "
            f"observed {sample} ({size:,} bytes). This official-client variant cannot be "
            "read by the documented UUID-header decoder. Exact skill order and frame delays "
            "are unavailable from NPK image tables. Supply a compatible PVF or an extracted "
            "script folder containing .chr/.lst/.skl/.ani files. The source was opened read-only."
        )

    def paths(self, suffix: str | None = None) -> tuple[str, ...]:
        return tuple(p for p in self.entries if suffix is None or p.endswith(suffix.lower()))

    def __contains__(self, path: str) -> bool:
        try:
            return normalize_path(path) in self.entries
        except ValueError:
            return False

    def get_bytes(self, path: str) -> bytes:
        name = normalize_path(path)
        with self._lock:
            if name in self._cache:
                self._cache.move_to_end(name)
                return self._cache[name]
            entry = self.entries[name]
            aligned = (entry.size + 3) & ~3
            with self.path.open("rb") as stream:
                stream.seek(entry.offset)
                raw = stream.read(aligned)
            if len(raw) != aligned:
                raise PvfFormatError(f"Truncated PVF entry: {name}")
            padded = decrypt_words(raw, entry.crc32)
            data = padded[:entry.size]
            if self.verify_crc and zlib.crc32(padded, entry.number) != entry.crc32:
                raise PvfFormatError(f"CRC32 mismatch for PVF entry: {name}")
            if len(data) <= self._cache_limit:
                while self._cache and self._cache_size + len(data) > self._cache_limit:
                    _, evicted = self._cache.popitem(last=False)
                    self._cache_size -= len(evicted)
                self._cache[name] = data
                self._cache_size += len(data)
            return data

    def get_string(self, index: int) -> str:
        with self._lock:
            if self._strings is None:
                self._strings = self.get_bytes("stringtable.bin")
                if len(self._strings) < 8:
                    raise ScriptFormatError("stringtable.bin is truncated.")
                self._string_count = struct.unpack_from("<I", self._strings)[0]
                if (self._string_count + 1) * 4 + 4 > len(self._strings):
                    raise ScriptFormatError("stringtable.bin has an invalid offset table.")
            if not 0 <= index < self._string_count:
                raise ScriptFormatError(f"String index {index} outside stringtable.bin.")
            start, end = struct.unpack_from("<2I", self._strings, 4 + index * 4)
            if not (0 <= start <= end <= len(self._strings) - 4):
                raise ScriptFormatError(f"Invalid string offsets at index {index}.")
            return decode_text(self._strings[4 + start:4 + end], self.encoding).rstrip("\0")

    def _resolve_link(self, table_id: int, key: str) -> str:
        if self._link_paths is None:
            self._link_paths = dict(list_entries(self.tokens("n_string.lst", resolve_links=False))) \
                if "n_string.lst" in self else {}
        if table_id not in self._link_tables:
            table = {}
            path = self._link_paths.get(table_id)
            if path and path in self:
                for line in decode_text(self.get_bytes(path), self.encoding).splitlines():
                    if ">" in line:
                        name, value = line.split(">", 1)
                        table[name.strip()] = value.strip()
            self._link_tables[table_id] = table
        return self._link_tables[table_id].get(key, key)

    def tokens(self, path: str, resolve_links: bool = True) -> tuple[ScriptToken, ...]:
        data = self.get_bytes(path)
        if not data.startswith(b"\xb0\xd0"):
            return tokenize_text(decode_text(data, self.encoding))
        if (len(data) - 2) % 5:
            raise ScriptFormatError(f"Script token stream has an incomplete token: {path}")
        result = []
        table_id = None
        for offset in range(2, len(data), 5):
            kind = data[offset]
            raw = struct.unpack_from("<f" if kind == 4 else "<i", data, offset + 1)[0]
            value = raw
            if kind in (5, 6, 7, 8, 10):
                value = self.get_string(int(raw))
                if kind == 10 and table_id is not None and resolve_links:
                    value = self._resolve_link(table_id, value)
            elif kind == 9:
                table_id = int(raw)
            elif kind not in (2, 3, 4):
                raise ScriptFormatError(f"Unknown script token type {kind} at {offset}: {path}")
            result.append(ScriptToken(kind, value, raw))
        return tuple(result)


class DirectorySource(_SourceMixin):
    """Read a user-supplied extracted script tree without following symlinks out."""
    _EXTENSIONS = {".chr", ".lst", ".skl", ".ani", ".als", ".nut", ".str", ".txt", ".act", ".atk", ".obj", ".co"}

    def __init__(self, root: str | Path, *, encoding: str = "utf-8"):
        self.root = Path(root).resolve()
        self.encoding = encoding
        self._lock = threading.RLock()
        self._strings = None
        self._string_count = 0
        self._link_paths = None
        self._link_tables = {}
        if not self.root.is_dir():
            raise NotADirectoryError(self.root)
        self._files = {}
        for path in self.root.rglob("*"):
            if not path.is_file() or (path.suffix.lower() not in self._EXTENSIONS and path.name.casefold() != "stringtable.bin"):
                continue
            if not path.resolve().is_relative_to(self.root):
                continue
            self._files[normalize_path(path.relative_to(self.root).as_posix())] = path

    def paths(self, suffix: str | None = None) -> tuple[str, ...]:
        return tuple(p for p in self._files if suffix is None or p.endswith(suffix.lower()))

    def __contains__(self, path: str) -> bool:
        try:
            return normalize_path(path) in self._files
        except ValueError:
            return False

    def get_bytes(self, path: str) -> bytes:
        file = self._files[normalize_path(path)]
        if not file.resolve().is_relative_to(self.root):
            raise ValueError("Script path resolves outside the source folder.")
        if file.stat().st_size > 64 * 1024 * 1024:
            raise ScriptFormatError("Extracted script exceeds the64MiB per-file bound.")
        return file.read_bytes()

    # Decrypted extracted token streams use the same checked string-table
    # layout as a supported PVF. No official-container decryption is implied.
    get_string = PvfArchive.get_string
    _resolve_link = PvfArchive._resolve_link

    def tokens(self, path: str, resolve_links: bool = True) -> tuple[ScriptToken, ...]:
        data = self.get_bytes(path)
        if data.startswith(b"\xb0\xd0"):
            if "stringtable.bin" not in self:
                raise ScriptFormatError("Extracted binary script tokens need their original PVF stringtable.bin. Use decompiled text scripts.")
            return PvfArchive.tokens(self, path, resolve_links)
        return tokenize_text(decode_text(data, self.encoding))


def open_source(path: str | Path, *, encoding: str = "utf-8") -> ScriptSource:
    file = Path(path)
    return DirectorySource(file, encoding=encoding) if file.is_dir() else PvfArchive(file, encoding=encoding)
