"""Read the user's existing, attributed public skill index without changing it.

Names/ownership come from recorded Wiki metadata. Resource-name candidates never
become an animation, a verified dependency, or a source of frame timing.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote


@dataclass(frozen=True, slots=True)
class PublicCharacter:
    id: str
    key: str
    name: str
    name_en: str
    family: str
    source_path: str


@dataclass(frozen=True, slots=True)
class PublicJob:
    id: str
    character_id: str
    name: str
    name_en: str
    source_path: str


@dataclass(frozen=True, slots=True)
class PublicSkill:
    id: str
    pageid: int
    name: str
    type: str
    removed: bool
    source_url: str
    revision_id: int | None
    revision_timestamp: str
    source_path: str
    owners: tuple[dict, ...]
    animation_paths: tuple[str, ...] = ()
    status: str = "animation-unresolved"
    required_level: int | None = None
    level_text: str = ""
    categories: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ResourceCandidate:
    npk: str
    evidence: str
    relation_type: str
    detail: str
    verified_runtime: bool = False


@dataclass(frozen=True, slots=True)
class ReplayReference:
    path: str
    relative_path: str
    owner_folder: str
    match_kind: str
    evidence: str


# These are the client's explicit replay folder identities, not inferred shared
# body aliases. Creator and Dark Knight have their own replay directories.
REPLAY_OWNERS = {
    "Male Slayer": "Swordman", "Female Slayer": "AtSwordman",
    "Female Fighter": "Fighter", "Male Fighter": "ATFighter",
    "Male Gunner": "Gunner", "Female Gunner": "ATGunner",
    "Female Mage": "Mage", "Male Mage": "ATMage",
    "Male Priest": "Priest", "Female Priest": "ATPriest",
    "Thief": "Thief", "Knight": "Knight", "Demonic Lancer": "DemonicLancer",
    "Agent": "GunBlader", "Archer": "Archer", "Creator": "CreatorMage", "Dark Knight": "DSSwordman",
}


def _name_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def replay_recordings(root: str | Path, owner_folder: str) -> tuple[ReplayReference, ...]:
    """List same-owner client recordings without needing a public Wiki index."""
    if owner_folder not in REPLAY_OWNERS.values():
        return ()
    base = Path(root) / "Replay/SkillReplay"
    folder = base / owner_folder
    if not folder.is_dir():
        return ()
    try:
        with os.scandir(folder) as files:
            paths = [Path(item.path) for item in files if item.is_file() and item.name.casefold().endswith(".rep")]
    except OSError:
        return ()
    return tuple(ReplayReference(str(path), path.relative_to(base).as_posix(), owner_folder,
                  "owner-directory-recording", "角色身份取自客戶端錄製資料夾；檔名不作已核實的公開技能／轉職對應。")
                 for path in sorted(paths, key=lambda path: path.name.casefold()))


class PublicCatalog:
    """17 source character families plus optional common skills; no game edits."""
    source_kind = "public-reference"

    def __init__(self, root: str | Path):
        root = Path(root)
        candidates = (root, root / "数据列表", root / "ImagePacks2" / "数据列表")
        self.root = next((folder for folder in candidates if (folder / "公开技能目录.json").is_file()), root)
        self.skill_path = self.root / "公开技能目录.json"
        self.class_path = self.root / "公开职业目录.json"
        with self.skill_path.open("r", encoding="utf-8-sig") as stream:
            self._rows = json.load(stream)
        if not isinstance(self._rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("owners"), list)
                                                 or "pageid" not in row or not isinstance(row.get("title"), str) for row in self._rows):
            raise ValueError("公開技能目錄結構不完整，未建立猜測角色與技能。")
        for row in self._rows:
            try:
                row["pageid"] = int(row["pageid"])
            except (ValueError, TypeError, OverflowError) as error:
                raise ValueError("公開技能頁面 ID 不完整。") from error
            for owner in row["owners"]:
                if not isinstance(owner, dict) or not all(isinstance(owner.get(key), str) and owner[key]
                                                          for key in ("base", "name")):
                    raise ValueError("公開技能的職業歸屬結構不完整。")
        self._classes = {}
        if self.class_path.is_file():
            with self.class_path.open("r", encoding="utf-8-sig") as stream:
                classes = json.load(stream)
            if not isinstance(classes, list):
                raise ValueError("公開職業目錄結構不完整。")
            self._classes = {row["title"]: row for row in classes if isinstance(row, dict) and "title" in row}
        self._owners = {}
        for row in self._rows:
            for owner in row["owners"]:
                base, name = owner.get("base"), owner.get("name")
                if base and name:
                    self._owners[(base, name)] = owner
        self._by_id = {str(row["pageid"]): row for row in self._rows}
        self.database = self.root / "DFO资源关系.sqlite"
        self._resource_cache: dict[int, tuple[ResourceCandidate, ...]] | None = None
        game_roots = (root, self.root.parent.parent)
        self.replay_root = next((p / "Replay/SkillReplay" for p in game_roots if (p / "Replay/SkillReplay").is_dir()), None)
        self._replay_index: dict[str, tuple[Path, ...]] | None = None
        self._asset_packages: dict[str, tuple[str, ...]] = {}
        self._replay_digests: dict[tuple, str] = {}
        self.warnings = []

    def characters(self, include_common: bool = False) -> tuple[PublicCharacter, ...]:
        result = {}
        for (base, _), owner in self._owners.items():
            if not include_common and (owner.get("base_cn") == "通用技能" or owner.get("base") == "Common"):
                continue
            result[base] = PublicCharacter("public:" + base, base, owner.get("base_cn") or base, base,
                                           owner.get("family", ""), str(self.skill_path))
        return tuple(sorted(result.values(), key=lambda item: item.name_en))

    def _character(self, character: PublicCharacter | str) -> PublicCharacter:
        if isinstance(character, PublicCharacter):
            return character
        return next(item for item in self.characters(include_common=True) if character in (item.id, item.key, item.name))

    def jobs(self, character: PublicCharacter | str) -> tuple[PublicJob, ...]:
        character = self._character(character)
        result = [PublicJob(character.id + "|" + name, character.id, owner.get("name_cn") or name,
                            name, str(self.skill_path)) for (base, name), owner in self._owners.items() if base == character.key]
        return tuple(sorted(result, key=lambda job: (job.name_en != character.key, job.name_en)))

    def skills(self, character: PublicCharacter | str, job: PublicJob | str | None = None,
               *, include_removed: bool = False) -> tuple[PublicSkill, ...]:
        character = self._character(character)
        if job is not None and not isinstance(job, PublicJob):
            job = next(item for item in self.jobs(character) if job in (item.id, item.name_en, item.name))
        if isinstance(job, PublicJob) and job.character_id != character.id:
            raise ValueError("公開職業不屬於目前角色。")
        result = []
        for row in self._rows:
            if row.get("removed") and not include_removed:
                continue
            if not any(owner.get("base") == character.key and (job is None or owner.get("name") == job.name_en)
                       for owner in row["owners"]):
                continue
            result.append(self._skill(row))
        return tuple(sorted(result, key=lambda skill: (skill.name.casefold(), skill.pageid)))

    def _skill(self, row) -> PublicSkill:
        level_text = str(row.get("required_level") or "").strip()
        level = int(level_text) if re.fullmatch(r"\d{1,3}", level_text) else None
        categories = row.get("categories", ())
        return PublicSkill("public-skill:" + str(row["pageid"]), int(row["pageid"]), row["title"],
            row.get("type", ""), bool(row.get("removed")), row.get("url", ""), row.get("revid"),
            row.get("revision_timestamp", ""), str(self.skill_path), tuple(row["owners"]),
            required_level=level, level_text=level_text,
            categories=tuple(str(value) for value in categories) if isinstance(categories, (list, tuple)) else ())

    def common_skills(self) -> tuple[PublicSkill, ...]:
        """Only rows explicitly owned by the public Common category."""
        return tuple(self._skill(row) for row in self._rows if not row.get("removed") and any(
            owner.get("base") == "Common" or owner.get("base_cn") == "通用技能" for owner in row["owners"]))

    def _connect(self):
        path = str(self.database.resolve()).replace("\\", "/")
        uri = ("file:////" + quote(path.lstrip("/"), safe="/:()") if path.startswith("//")
               else "file:///" + quote(path, safe="/:()")) + "?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True)
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA temp_store=MEMORY")
        return connection

    def resource_candidates(self, skill: PublicSkill | str | int) -> tuple[ResourceCandidate, ...]:
        """Return original evidence for separate inspection; never play it as ANI."""
        pageid = skill.pageid if isinstance(skill, PublicSkill) else int(str(skill).removeprefix("public-skill:"))
        if self._resource_cache is None:
            if not self.database.is_file():
                self._resource_cache = {}
                return ()
            cache = {}
            try:
                with closing(self._connect()) as connection:
                    rows = connection.execute("SELECT r.skill_id,p.filename,r.evidence,r.relation_type,r.detail FROM relations r "
                        "JOIN packages p ON p.id=r.package_id WHERE r.skill_id IS NOT NULL ORDER BY p.filename").fetchall()
                for row in rows:
                    cache.setdefault(row[0], []).append(ResourceCandidate(*row[1:]))
            except sqlite3.Error as error:
                self.warnings.append("既有資源候選索引暫不可讀：" + str(error))
            self._resource_cache = {key: tuple(value) for key, value in cache.items()}
        return self._resource_cache.get(pageid, ())

    def replay_candidates(self, skill: PublicSkill, character: PublicCharacter | str) -> tuple[ReplayReference, ...]:
        """Link a page to same-owner recording filenames, never claim PVF calls.

        Filenames and recorded folder ownership are evidence for an entry point;
        the selected replay must still pass its own format/CRC/draw validation.
        """
        character = self._character(character)
        folder = REPLAY_OWNERS.get(character.key)
        if not folder or self.replay_root is None:
            return ()
        if self._replay_index is None:
            self._replay_index = {}
        if folder.casefold() not in self._replay_index:
            try:
                with os.scandir(self.replay_root / folder) as files:
                    self._replay_index[folder.casefold()] = tuple(Path(p.path) for p in files
                        if p.is_file() and p.name.casefold().endswith(".rep"))
            except OSError:
                self.warnings.append("部分客戶端錄製目錄暫不可讀，保留其他來源檢視入口。")
                self._replay_index[folder.casefold()] = ()
        wanted = _name_key(skill.name)
        from .skill_links import REVIEWED_REPLAY_LINKS
        reviewed = REVIEWED_REPLAY_LINKS.get((character.key, skill.pageid))
        rows = []
        for path in self._replay_index.get(folder.casefold(), ()):
            stem = re.sub(r"_VP\d+$", "", path.stem, flags=re.I)
            key = _name_key(stem)
            exact = key == wanted
            plural = not exact and wanted.endswith("s") and key == wanted[:-1]
            linked = False
            if reviewed and path.name.casefold() == reviewed["filename"].casefold():
                try:
                    stat = path.stat()
                    digest_key = str(path), stat.st_size, stat.st_mtime_ns
                    if stat.st_size <= 64 * 1024 * 1024 and digest_key not in self._replay_digests:
                        with path.open("rb") as handle:
                            self._replay_digests[digest_key] = hashlib.file_digest(handle, "sha256").hexdigest()
                    linked = self._replay_digests.get(digest_key) == reviewed["sha256"]
                except OSError:
                    linked = False
            if not (exact or plural or linked):
                continue
            kind = "reviewed-explicit-fx-reference" if linked else "same-owner-exact-filename" if exact else "same-owner-singular-name-candidate"
            evidence = ("同角色／性別資料夾與技能英文名去標點相同" if exact else
                        "同角色資料夾；技能英文名末尾複數與錄製檔單數相符，技能關係仍待核實")
            if linked:
                evidence = reviewed["evidence"]
            rows.append(ReplayReference(str(path), path.relative_to(self.replay_root).as_posix(), folder, kind, evidence))
        return tuple(sorted(rows, key=lambda item: ("_vp" in item.relative_path.casefold(), item.relative_path.casefold())))

    def candidate_compatible(self, candidate: ResourceCandidate, character: PublicCharacter | str) -> tuple[bool, str]:
        """Reject explicit owner/gender conflicts; compatibility is not proof."""
        character = self._character(character)
        owner = REPLAY_OWNERS.get(character.key, "").casefold()
        if owner in ("creatormage", "dsswordman"):
            return False, "此角色沒有可推測共用的 NPK 身體／效果歸屬，未自動套用名稱候選。"
        expected_at = owner.startswith("at")
        family = owner[2:] if expected_at else owner
        match = re.match(r"sprite_character_([a-z]+)_(?:effect_(.*)|((?:at)?equipment)_)", candidate.npk.casefold())
        if not match:
            return False, "圖片包缺少可確認的角色／性別前綴，未自動套用。"
        actual_family, effect, equipment = match.groups()
        actual_at = (effect.startswith("at") and not effect.startswith("attack")) if effect is not None else equipment.startswith("at")
        if actual_family != family or bool(actual_at) != expected_at:
            return False, "圖片包角色或 at 性別前綴與目前角色不符，已排除自動檢視。"
        return True, "角色／性別前綴相符，仍只是名稱候選，並非已核實技能引用。"

    def image_package_candidates(self, image_path: str) -> tuple[str, ...]:
        """Find an exact indexed IMG path; this does not establish skill identity."""
        path = image_path.replace("\\", "/").lower().strip()
        if path in self._asset_packages:
            return self._asset_packages[path]
        found = ()
        if self.database.is_file():
            try:
                with closing(self._connect()) as connection:
                    rows = connection.execute("SELECT DISTINCT p.filename FROM assets a JOIN packages p ON p.id=a.package_id "
                                              "WHERE a.path=? ORDER BY p.filename", (path,)).fetchall()
                found = tuple(row[0] for row in rows)
            except sqlite3.Error:
                pass
        self._asset_packages[path] = found
        return found

    def prime_image_packages(self, image_paths) -> None:
        """Resolve this replay's paths together using the existing path index."""
        paths = sorted({str(path).replace("\\", "/").lower().strip() for path in image_paths
                        if str(path).lower().endswith(".img")} - self._asset_packages.keys())
        if not paths or not self.database.is_file():
            return
        try:
            with closing(self._connect()) as connection:
                for start in range(0, len(paths), 256):
                    batch = paths[start:start + 256]
                    rows = connection.execute("SELECT a.path,p.filename FROM assets a JOIN packages p ON p.id=a.package_id "
                        "WHERE a.path IN (" + ",".join("?" for _ in batch) + ") ORDER BY p.filename", batch).fetchall()
                    found = {path: [] for path in batch}
                    for path, filename in rows:
                        if filename not in found[path]:
                            found[path].append(filename)
                    self._asset_packages.update((path, tuple(names)) for path, names in found.items())
        except sqlite3.Error:
            pass

    def cached_wikitext(self, skill: PublicSkill) -> str:
        row = self._by_id.get(str(skill.pageid), {})
        relative = str(row.get("cache", "")).replace("\\", "/")
        if not relative or ".." in Path(relative).parts or Path(relative).is_absolute():
            return ""
        path = self.root / relative
        try:
            if not path.resolve().is_relative_to(self.root.resolve()) or path.stat().st_size > 8 * 1024 * 1024:
                return ""
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            page = data["query"]["pages"][str(skill.pageid)]
            revision = page["revisions"][0]
            text = revision.get("*", revision.get("slots", {}).get("main", {}).get("*", ""))
            if revision.get("revid") != skill.revision_id or not isinstance(text, str):
                return ""
            expected = row.get("content_sha256")
            if expected and hashlib.sha256(text.encode()).hexdigest() != expected:
                return ""
            return text
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return ""

    def source_description(self, skill: PublicSkill) -> str:
        text = self.cached_wikitext(skill)
        match = re.search(r"\|Description\s*=\s*(.*?)(?=\n\|[A-Za-z]|\Z)", text, re.S | re.I)
        if not match:
            return ""
        description = re.sub(r"<br\s*/?>|</br>", "\n", match[1], flags=re.I)
        description = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", description)
        description = re.sub(r"\[\[([^\]]+)\]\]", r"\1", description)
        description = re.sub(r"\{\{IconLink\|([^}|]+)[^}]*\}\}", r"\1", description, flags=re.I)
        description = re.sub(r"<[^>]+>|'{2,5}", "", description)
        return html.unescape(description).strip()[:1800]

    def detail(self, skill: PublicSkill, *, include_candidates: bool = True) -> str:
        text = ["公開技能資料；目前原生技能編排與逐姿勢時長尚未解析，沒有可播放序列。",
                "類型：" + (skill.type or "未記錄"), "來源：" + skill.source_url,
                f"頁面修訂：{skill.revision_id}；時間：{skill.revision_timestamp}"]
        if skill.removed:
            text.append("此公開頁面標記為已移除／歷史技能。")
        if include_candidates:
            for candidate in self.resource_candidates(skill):
                text.append(f"候選圖片包（待核實）：{candidate.npk}；證據：{candidate.evidence} / {candidate.relation_type}；{candidate.detail}")
        return "\n".join(text)
