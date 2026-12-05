"""Reference-only outfit choices recovered from same-job client recordings.

The character's filename-based 0000 preview is not an official advancement
outfit table. A recovered recording outfit says exactly which existing wardrobe
items the checked client demonstration drew; it makes no claim about the game's
automatic advancement clothing. No pixels, source commands or timing are edited.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
from pathlib import Path
from typing import Callable

from .wardrobe_state import SLOTS


@dataclass(frozen=True)
class JobOutfitOption:
    id: str
    job_id: str
    label: str
    available: bool
    verified_official: bool = False
    outfit: dict[str, dict] | None = None
    source_paths: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    kind: str = "job_outfit_unresolved"
    sort_index: int = 0
    character_id: str = ""
    source_key: str = ""


def _value(row, name, default=""):
    return row.get(name, default) if isinstance(row, dict) else getattr(row, name, default)


def _label(job):
    return str(_value(job, "label") or _value(job, "name") or _value(job, "name_en") or _value(job, "id"))


def _path(value):
    return str(value).replace("\\", "/").casefold()


def _slot(path):
    path = _path(path)
    if "/avatar/" not in path:
        return ""
    return path.split("/avatar/", 1)[1].split("/", 1)[0]


def _is_base(wardrobe, job):
    identity = str(_value(job, "id"))
    return (identity == wardrobe.character_id
            or identity == wardrobe.character_id + "|" + wardrobe.character_id.removeprefix("public:")
            or identity == wardrobe.character_id + "#growtype:0"
            or _value(job, "index", None) == 0)


def _job_rows(wardrobe, jobs):
    """Only actual jobs; image/replay browsers and virtual states are not jobs."""
    return tuple(job for job in jobs if _value(job, "id")
                 and not str(_value(job, "id")).endswith(("#images", "#recordings"))
                 and not _value(job, "variant_kind") and not _value(job, "parent_job_id")
                 and not _is_base(wardrobe, job))


def _base_option(wardrobe, jobs):
    base_job = next((job for job in jobs if _is_base(wardrobe, job)), None)
    return JobOutfitOption("base:" + wardrobe.character_id,
        str(_value(base_job, "id")), "未轉職 · 基礎來源預覽", bool(wardrobe.slots),
        outfit={slot: dict(choice) for slot, choice in wardrobe.default_outfit.items()},
        source_paths=tuple(dict.fromkeys(path for slot in wardrobe.slots for item in slot.items
            if item.id == wardrobe.default_outfit.get(slot.id, {}).get("item_id") for path in item.source_paths)),
        notes=("基礎來源部件預覽；尚未取得官方創角／轉職預設服裝表。",), kind="base_source_outfit",
        character_id=wardrobe.character_id, source_key=wardrobe.source_key)


def _unresolved(wardrobe, job, notes=()):
    job_id = str(_value(job, "id"))
    return JobOutfitOption("unresolved:" + job_id, job_id,
        _label(job) + " · 預設搭配來源待核實", False,
        notes=tuple(notes) or ("尚無可核對的此職業客戶端示範搭配；官方轉職預設服裝表仍未知。",),
        character_id=wardrobe.character_id, source_key=wardrobe.source_key)


def options_for_character(wardrobe, jobs, *, references=()):
    """Base at index0, actual jobs in source order, then caller-owned presets.

    Local saved outfits are deliberately not read here. The caller appends them
    after these source choices and preserves their existing persistence rules.
    """
    jobs = tuple(jobs)
    rows = [_base_option(wardrobe, jobs)]
    for job in _job_rows(wardrobe, jobs):
        job_id = str(_value(job, "id"))
        found = [row for row in references if row.job_id == job_id
                 and row.character_id == wardrobe.character_id and row.source_key == wardrobe.source_key]
        rows.extend(found or (_unresolved(wardrobe, job),))
    return tuple(replace(row, sort_index=index,
        outfit={slot: dict(choice) for slot, choice in row.outfit.items()} if row.outfit is not None else None)
        for index, row in enumerate(rows))


def default_for_job(wardrobe, jobs, job_id, *, references=()):
    """Choose a unique verified recording outfit; keep unknown identity honest."""
    jobs = tuple(jobs)
    options = options_for_character(wardrobe, jobs, references=references)
    base = options[0]
    selected = next((job for job in jobs if str(_value(job, "id")) == job_id), None)
    # A declared virtual-state parent is a known relationship, not a name guess.
    parent = str(_value(selected, "parent_job_id"))
    effective_id = parent or job_id
    if not effective_id or effective_id == base.job_id or (selected is not None and _is_base(wardrobe, selected)):
        return base
    found = tuple(row for row in options if row.job_id == effective_id and row.available and row.outfit is not None)
    if len(found) == 1:
        return replace(found[0], job_id=job_id,
            notes=found[0].notes + (("變身入口沿用已明示的原職業示範搭配。",) if parent else ()))
    reason = ("此職業的客戶端錄製有不同搭配；請在專用清單選擇具名示範來源。" if len(found) > 1 else
              "目前沒有可核對的此職業示範搭配；官方轉職預設服裝表仍未知。")
    detail = tuple(note for row in options if row.job_id == effective_id for note in row.notes)
    return replace(base, id="fallback:" + job_id, job_id=job_id,
        label=(_label(selected) if selected else job_id) + " · 基礎預覽（職業搭配待核實）",
        kind="base_outfit_fallback", notes=(reason, *detail, *base.notes))


def recover_recorded_outfit(wardrobe, job_id, job_label, recordings, *, source_paths=()):
    """Recover one unambiguous item set from already parsed REP observations.

    ``recordings`` is an iterable of (display name, SkillReplay). The public
    catalog's exact same-owner skill relationship is checked by discovery below.
    This pure adapter can also validate fixture recordings without file I/O.
    """
    lookup = {}
    for slot in wardrobe.slots:
        for item in slot.items:
            for name in item.entry_names:
                lookup.setdefault(_path(name), []).append((slot.id, item))
    choices = {slot: {"enabled": False, "item_id": None} for slot in SLOTS}
    choices.update({slot.id: {"enabled": False, "item_id": None} for slot in wardrobe.slots})
    used, sources, diagnostics, names, signatures = {}, list(source_paths), [], [], []
    recordings = tuple(recordings)
    if not recordings:
        diagnostics.append("沒有可讀的同職業客戶端示範錄製。")
    for label, replay in recordings:
        recorded_items = {}
        names.append(str(label))
        sources.append(replay.source_path)
        bodies = {_path(draw.image_path) for frame in replay.frames for draw in frame.layers
                  if draw.role == "body" and _slot(draw.image_path) == "skin"}
        if len(bodies) != 1:
            diagnostics.append(str(label) + "：沒有唯一的 avatar/skin 身體來源；未猜測演員。")
            continue
        paths = {_path(draw.image_path) for frame in replay.frames for draw in frame.layers
                 if draw.role in ("body", "clothes") and _slot(draw.image_path)}
        for path in sorted(paths):
            matches = lookup.get(path, ())
            if len(matches) != 1:
                diagnostics.append(str(label) + "：錄製部件" + ("沒有" if not matches else "有多個") + "精確時裝來源：" + path)
                continue
            slot, item = matches[0]
            if slot != _slot(path):
                diagnostics.append(str(label) + "：IMG 的部位與時裝部位不一致：" + path)
                continue
            previous = used.get(slot)
            if previous is not None and previous != item.id:
                diagnostics.append(str(label) + "：同一部位出現不同款式，未任選其中一件：" + slot)
                continue
            used[slot] = item.id
            recorded_items[slot] = item.id
            choices[slot] = {"enabled": True, "item_id": item.id}
            sources.extend(item.source_paths)
        if bodies and not all(len(lookup.get(path, ())) == 1 and lookup[path][0][0] == "skin" for path in bodies):
            diagnostics.append(str(label) + "：身體來源不屬於目前角色的唯一皮膚項目。")
        signature = tuple(sorted(recorded_items.items()))
        if signatures and signature != signatures[0]:
            diagnostics.append(str(label) + "：不同錄製的部位／款式不一致，未合併成單一搭配。")
        signatures.append(signature)
    if "skin" not in used and recordings:
        diagnostics.append("沒有可核對的目前角色皮膚來源。")
    available = bool(recordings) and not diagnostics
    signature = tuple(sorted((slot, choice["enabled"], choice["item_id"]) for slot, choice in choices.items()))
    identity = hashlib.sha256(repr((wardrobe.character_id, job_id, signature)).encode()).hexdigest()[:20]
    return JobOutfitOption("recorded:" + job_id + ":" + identity, job_id,
        job_label + " · 客戶端技能示範搭配", available,
        outfit=choices if available else None,
        source_paths=tuple(dict.fromkeys(sources)),
        notes=("只按客戶端示範實際 avatar IMG 引用對照現有時裝項目；不是已核實的官方轉職自動服裝表。",
               "核對錄製：" + "、".join(names),
               "未出現在錄製中的部位關閉；沒有混入基礎預覽或使用者搭配。", *diagnostics),
        kind="recorded_job_outfit" if available else "job_outfit_unresolved",
        character_id=wardrobe.character_id, source_key=wardrobe.source_key)


def discover_job_outfits(wardrobe, jobs, job_id, public_catalog, *, replay_loader: Callable | None = None,
                         max_recordings=4, progress=None):
    """Lazily check a bounded set of exact same-job, same-owner base recordings.

    Different recording item sets remain distinct named variants. A caller can
    cache this result per source/character/job. Unsupported REP is a parse
    diagnostic, never proof that a wardrobe item is missing. No online request
    or pixel decoding is performed.
    """
    jobs = tuple(jobs)
    job = next((row for row in jobs if str(_value(row, "id")) == job_id), None)
    if job is None:
        raise ValueError("職業不屬於目前角色。")
    if _is_base(wardrobe, job):
        return ()
    if _value(job, "parent_job_id") or _value(job, "variant_kind"):
        return (_unresolved(wardrobe, job, ("此入口是變身／狀態，未另造官方預設服裝。",)),)
    if public_catalog is None:
        return (_unresolved(wardrobe, job, ("目前沒有可核對的技能職業歸屬目錄。",)),)
    character = next((row for row in public_catalog.characters() if row.id == wardrobe.character_id), None)
    public_job = next((row for row in public_catalog.jobs(character) if row.id == job_id), None) if character else None
    if character is None or public_job is None:
        return (_unresolved(wardrobe, job, ("目前來源沒有此角色／職業的明示技能歸屬。",)),)
    if replay_loader is None:
        from .skill_replay import load_replay
        replay_loader = load_replay
    references = {}
    for skill in public_catalog.skills(character, public_job):
        for reference in public_catalog.replay_candidates(skill, character):
            if reference.match_kind not in ("same-owner-exact-filename", "reviewed-explicit-fx-reference"):
                continue
            # VP variant decoding may be unsupported, and is not needed to
            # identify the base demonstration outfit of this job.
            if "_vp" in Path(reference.path).stem.casefold():
                continue
            references.setdefault(str(reference.path), (skill, reference))
    candidates = sorted(references.values(), key=lambda pair: (pair[0].name.casefold(), pair[1].relative_path.casefold()))
    limit = max(1, min(16, int(max_recordings)))
    groups, diagnostics = {}, []
    for number, (skill, reference) in enumerate(candidates[:limit]):
        if progress:
            progress(f"核對職業示範搭配 {number + 1}/{min(limit, len(candidates))}…")
        try:
            replay = replay_loader(reference.path)
        except (OSError, ValueError) as exc:
            diagnostics.append(skill.name + "：錄製格式暫不支援或來源不可讀（非衣物缺少）：" + str(exc))
            continue
        try:
            option = recover_recorded_outfit(wardrobe, job_id, _label(job), ((skill.name, replay),),
                source_paths=(skill.source_path, skill.source_url, public_job.source_path))
        finally:
            # The next loader may allocate a complete decoded REP. Release
            # this one before evaluating that call, including invalid outfits.
            del replay
        if not option.available:
            diagnostics.extend(option.notes)
            continue
        signature = tuple(sorted((slot, choice["enabled"], choice["item_id"]) for slot, choice in option.outfit.items()))
        groups.setdefault(signature, []).append((skill.name, option))
    if not groups:
        return (_unresolved(wardrobe, job, diagnostics or ("此職業沒有已核對的同角色精確名稱客戶端示範錄製。",)),)
    result = []
    for group in groups.values():
        # Retain only small validated reference options between loads; keeping
        # every decoded recording here would multiply the memory peak.
        option = replace(group[0][1],
            source_paths=tuple(dict.fromkeys(path for _, row in group for path in row.source_paths)),
            notes=(group[0][1].notes[0], "核對錄製：" + "、".join(name for name, _ in group), *group[0][1].notes[2:]))
        suffix = " · " + "／".join(name for name, _ in group) if len(groups) > 1 else ""
        result.append(replace(option, label=option.label + suffix,
            notes=option.notes + (f"本次有界核對 {min(limit, len(candidates))}/{len(candidates)} 份基礎錄製；未聲稱已驗證此職業所有錄製。",)
                + (("不同示範錄製的搭配不一致，保留具名選項；重設時不會擅選。",) if len(groups) > 1 else ())
                + tuple(dict.fromkeys(diagnostics))))
    return tuple(result)
