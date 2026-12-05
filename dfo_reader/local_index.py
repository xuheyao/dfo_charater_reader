"""Explicit local script references and verified NPK directory lookup.

No game script is executed. Native icon ordinals come only from an explicit
script field. Archive candidates are checked against actual NPK entry names.
"""
from dataclasses import dataclass
from contextlib import closing
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import sqlite3
from urllib.parse import quote

from .animation import resolve_reference
from .pvf import normalize_path, token_sections


@dataclass(frozen=True, slots=True)
class ScriptIconReference:
    image_path: str
    image_index: int
    source_path: str
    source_sha256: str
    raw_image_path: str
    section: str = "icon"


@dataclass(frozen=True, slots=True)
class ScriptReference:
    source_path: str
    section: str
    raw_reference: str
    resolved_path: str
    kind: str
    depth: int = 0


class LocalAssetAmbiguity(ValueError):
    """An exact native path occurs more than once in one archive."""


def image_path_candidates(path):
    normalized = normalize_path(path)
    # A sprite-root-relative reference is accepted only after an exact indexed
    # entry check. This does not invent an archive name or a skill ordinal.
    return (normalized,) if normalized.startswith("sprite/") else (normalized, "sprite/" + normalized)


def read_skill_metadata(source, path, sections):
    icon, diagnostics, values, icon_count, level_count = None, [], {}, 0, 0
    for name, tokens in sections:
        raw = tuple(token.value for token in tokens if token.type != 9)
        if name in ("icon", "required level", "required level range", "pre required skill", "need sp", "need tp", "maximum level"):
            values[name] = raw
        if name == "required level":
            level_count += 1
        if name == "icon":
            icon_count += 1
            if icon is not None or len(raw) != 2 or not isinstance(raw[0], str) or type(raw[1]) is not int or raw[1] < 0 or not raw[0].casefold().endswith(".img"):
                diagnostics.append("[icon] 欄位不是唯一的 IMG 路徑與非負整數索引，未猜測圖示。")
                icon = None
                continue
            try:
                normalized = normalize_path(raw[0])
            except ValueError:
                diagnostics.append("[icon] 路徑不安全，沒有讀取外部檔案。")
                continue
            icon = ScriptIconReference(normalized, raw[1], path, sha256(source.get_bytes(path)).hexdigest(), raw[0])
    if icon_count > 1:
        icon = None
        diagnostics.append("有多個[icon]欄位，沒有自動選擇其中一個。")
    level_values = values.get("required level", ())
    level = level_values[0] if level_count == 1 and len(level_values) == 1 and type(level_values[0]) is int and 0 <= level_values[0] <= 999 else None
    if level_count > 1:
        diagnostics.append("有多個 [required level] 欄位，學習等級保留未知。")
    return icon, level, values, tuple(diagnostics)


def walk_skill_references(source, path, *, max_files=128, max_depth=8, max_references=4096):
    """Collect ACT/OBJ references; branches stay independent of playback."""
    pending, seen, references, diagnostics = [(path, 0)], set(), [], []
    while pending:
        current, depth = pending.pop(0)
        if current in seen:
            continue
        if len(seen) >= max_files:
            diagnostics.append(f"來源引用超過 {max_files} 份腳本，沒有繼續展開或猜測分支。")
            break
        seen.add(current)
        try:
            sections = token_sections(source.tokens(current))
        except (OSError, ValueError, KeyError) as error:
            diagnostics.append(f"{current} 引用尚未讀取：{error}")
            continue
        for section, tokens in sections:
            for token in tokens:
                if not isinstance(token.value, str) or token.type not in (6, 7, 8, 10):
                    continue
                raw = token.value
                suffix = PurePosixPath(raw.replace("\\", "/")).suffix.casefold()
                if suffix not in (".act", ".obj", ".ani", ".nut"):
                    continue
                if len(references) >= max_references:
                    diagnostics.append(f"來源引用超過 {max_references} 項，沒有繼續展開或猜測分支。")
                    return tuple(references), tuple(diagnostics)
                resolved = resolve_reference(source, current, raw)
                kind = ("direct_ani" if suffix == ".ani" and depth == 0 else "act_ani" if suffix == ".ani" else
                        "dynamic_script" if suffix == ".nut" else "action_script")
                references.append(ScriptReference(current, section, raw, resolved or "", kind, depth))
                if not resolved:
                    diagnostics.append(f"{current} [{section}] 找不到明示引用 {raw}。")
                elif suffix in (".act", ".obj"):
                    if depth >= max_depth:
                        diagnostics.append(f"{resolved} 超過 {max_depth} 層來源引用，沒有展開。")
                    else:
                        pending.append((resolved, depth + 1))
    return tuple(references), tuple(diagnostics)


class LocalAssetIndex:
    """Lookup exact paths via existing SQLite and actual NPK metadata only."""
    def __init__(self, root, files, open_archive, *, max_fallback_archives=64):
        self.root, self.files, self.open_archive = Path(root), files, open_archive
        self.max_fallback_archives = max_fallback_archives
        self._cache = {}
        self._indexed_archives = set()
        candidates = (self.root / "ImagePacks2/数据列表/DFO资源关系.sqlite", self.root / "数据列表/DFO资源关系.sqlite")
        self.database = next((path for path in candidates if path.is_file()), None)

    def _database_candidates(self, paths):
        if self.database is None:
            return ()
        path = str(self.database.resolve()).replace("\\", "/")
        uri = ("file:////" + quote(path.lstrip("/"), safe="/:()") if path.startswith("//") else "file:///" + quote(path, safe="/:()")) + "?mode=ro&immutable=1"
        try:
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                connection.execute("PRAGMA query_only=ON")
                rows = connection.execute("SELECT DISTINCT p.filename FROM assets a JOIN packages p ON p.id=a.package_id WHERE a.path IN ("
                    + ",".join("?" for _ in paths) + ") ORDER BY p.filename", paths).fetchall()
            return tuple(row[0].casefold() for row in rows if row[0].casefold() in self.files)
        except (sqlite3.Error, OSError):
            return ()

    def locations(self, paths):
        paths = tuple(dict.fromkeys(normalize_path(path) for path in paths))
        if paths in self._cache:
            return self._cache[paths]
        def verified(candidates):
            found = []
            for name in dict.fromkeys(candidates):
                try:
                    archive = self.open_archive(name)
                except (OSError, ValueError):
                    continue
                for path in paths:
                    entries = [entry for entry in archive.entries if entry.name.replace("\\", "/").casefold() == path]
                    if len(entries) > 1:
                        raise LocalAssetAmbiguity(f"{name} 有多個同名 IMG 條目：{path}；沒有自動選取第一份。")
                    if entries:
                        found.append((name, entries[0].name))
            return tuple(dict.fromkeys(found))

        # The installed SQLite is a candidate index, never proof of a path.
        # Successful exact entry checks avoid unrelated fallback metadata reads.
        result = verified(self._database_candidates(paths))
        if result:
            self._cache[paths] = result
            return result
        family = next((match.group(1) for path in paths if (match := re.match(r"sprite/character/([^/]+)/", path))), "")
        fallback = [name for name in self.files if not family or "_" + family + "_" in name]
        fallback.sort(key=lambda name: (not name.endswith("_effect.npk"), name))
        if len(self.files) <= self.max_fallback_archives:
            fallback.extend(self.files)
        result = verified(fallback[:self.max_fallback_archives])
        self._cache[paths] = result
        return result
