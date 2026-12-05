"""Strict, independent local wardrobe UI state; client assets remain read-only."""
from __future__ import annotations
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

SLOTS = ("skin", "shoes", "pants", "coat", "belt", "neck", "face", "hair", "cap")
OPTIONAL_SLOTS = ("aura", "weapon")
SCHEMA_VERSION = 1
MAX_BYTES = 16 * 1024 * 1024
DEFAULT_PRELOAD_CHARACTERS = ("public:Archer", "public:Male Fighter", "public:Male Gunner", "public:Female Gunner")
_PRELOAD_ID_ALIASES = dict(zip(DEFAULT_PRELOAD_CHARACTERS, ("archer", "atfighter", "gunner", "atgunner")))


class WardrobeStateError(ValueError):
    pass


class SessionStoreError(WardrobeStateError):
    pass


@dataclass(frozen=True)
class SlotState:
    enabled: bool
    item_id: str | None
    previous_enabled: bool = False
    previous_item_id: str | None = None
    default_active: bool = True
    browse_page: int = 0
    has_previous: bool = False


@dataclass(frozen=True)
class CharacterWardrobeState:
    character_id: str
    slots: dict[str, SlotState]
    source_key: str = ""


@dataclass(frozen=True)
class RestoreResult:
    state: CharacterWardrobeState
    saved_state: CharacterWardrobeState | None
    missing_sources: tuple[str, ...] = ()
    writable: bool = True


@dataclass(frozen=True)
class WardrobePreset:
    id: str
    label: str
    state: CharacterWardrobeState


@dataclass(frozen=True)
class SourcePreferences:
    source_key: str
    preload_character_ids: tuple[str, ...] = DEFAULT_PRELOAD_CHARACTERS
    last_character_id: str = ""


@dataclass(frozen=True)
class PoseOutfitTemplate:
    job_id: str
    label: str
    state: CharacterWardrobeState


@dataclass(frozen=True)
class SessionState:
    characters: tuple[CharacterWardrobeState, ...] = ()
    wardrobe_presets: tuple[WardrobePreset, ...] = ()
    sources: tuple[SourcePreferences, ...] = ()
    pose_templates: tuple[PoseOutfitTemplate, ...] = ()

    def upsert_pose_template(self, template: PoseOutfitTemplate):
        template = _pose_template_from_dict(asdict(template))
        key = template.state.source_key, template.state.character_id, template.job_id
        others = tuple(item for item in self.pose_templates
                       if (item.state.source_key, item.state.character_id, item.job_id) != key)
        return replace(self, pose_templates=others + (template,))

    def remove_pose_template(self, source_key: str, character_id: str, job_id: str):
        return replace(self, pose_templates=tuple(item for item in self.pose_templates
            if (item.state.source_key, item.state.character_id, item.job_id) != (source_key, character_id, job_id)))

    def upsert_source(self, preferences: SourcePreferences):
        preferences = _source_from_dict(asdict(preferences))
        others = tuple(item for item in self.sources if item.source_key != preferences.source_key)
        return replace(self, sources=others + (preferences,))

    def upsert_character(self, state: CharacterWardrobeState):
        state = _character_from_dict(asdict(state))
        key = state.source_key, state.character_id
        others = tuple(item for item in self.characters if (item.source_key, item.character_id) != key)
        return replace(self, characters=others + (state,))

    def upsert_preset(self, preset: WardrobePreset):
        preset = _preset_from_dict(asdict(preset))
        position = next((i for i, item in enumerate(self.wardrobe_presets) if item.id == preset.id), len(self.wardrobe_presets))
        rows = [item for item in self.wardrobe_presets if item.id != preset.id]
        rows.insert(position, preset)
        return replace(self, wardrobe_presets=tuple(rows))

    def remove_preset(self, preset_id: str):
        if not any(item.id == preset_id for item in self.wardrobe_presets):
            raise WardrobeStateError("找不到這個搭配預設。")
        return replace(self, wardrobe_presets=tuple(item for item in self.wardrobe_presets if item.id != preset_id))


def _text(value, name, *, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > 4096 or any(ord(c) < 32 for c in value):
        raise WardrobeStateError(name + "必須是有效文字。")
    return value


def _keys(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= set(value) or set(value) - set(required) - set(optional):
        raise WardrobeStateError("搭配狀態包含缺少或不支援的欄位。")
    return value


def _slot_from_dict(raw):
    raw = _keys(raw, {"enabled", "item_id", "previous_enabled", "previous_item_id", "default_active", "browse_page", "has_previous"})
    for key in ("enabled", "previous_enabled", "default_active", "has_previous"):
        if type(raw[key]) is not bool:
            raise WardrobeStateError(key + "必須是開啟或關閉。")
    for key in ("item_id", "previous_item_id"):
        if raw[key] is not None:
            _text(raw[key], key)
    if type(raw["browse_page"]) is not int or not 0 <= raw["browse_page"] <= 100_000:
        raise WardrobeStateError("選款頁碼不正確。")
    return SlotState(**raw)


def _character_from_dict(raw):
    raw = _keys(raw, {"character_id", "slots", "source_key"})
    _text(raw["character_id"], "角色 ID")
    _text(raw["source_key"], "來源 ID", empty=True)
    if (not isinstance(raw["slots"], dict) or not set(SLOTS) <= set(raw["slots"])
            or set(raw["slots"]) - set(SLOTS) - set(OPTIONAL_SLOTS)):
        raise WardrobeStateError("搭配狀態必須包含九個標準部位。")
    return CharacterWardrobeState(raw["character_id"], {slot: _slot_from_dict(value) for slot, value in raw["slots"].items()}, raw["source_key"])


def _preset_from_dict(raw):
    raw = _keys(raw, {"id", "label", "state"})
    return WardrobePreset(_text(raw["id"], "預設 ID"), _text(raw["label"], "搭配名稱"), _character_from_dict(raw["state"]))


def _source_from_dict(raw):
    raw = _keys(raw, {"source_key", "preload_character_ids", "last_character_id"})
    _text(raw["source_key"], "來源 ID")
    _text(raw["last_character_id"], "上次角色 ID", empty=True)
    values = raw["preload_character_ids"]
    if not isinstance(values, (list, tuple)) or len(values) > 256:
        raise WardrobeStateError("預載角色必須是有界的角色 ID 清單。")
    values = tuple(_text(value, "預載角色 ID") for value in values)
    if len(set(values)) != len(values):
        raise WardrobeStateError("預載角色包含重複 ID。")
    return SourcePreferences(raw["source_key"], values, raw["last_character_id"])


def _pose_template_from_dict(raw):
    raw = _keys(raw, {"job_id", "label", "state"})
    return PoseOutfitTemplate(_text(raw["job_id"], "姿勢服裝的職業 ID", empty=True),
        _text(raw["label"], "姿勢專屬服裝名稱"), _character_from_dict(raw["state"]))


def pose_outfit_template(session, source_key, character_id, job_id):
    return next((item for item in session.pose_templates
        if (item.state.source_key, item.state.character_id, item.job_id) == (source_key, character_id, job_id)), None)


def _available_character(value, available):
    if value in available:
        return value
    alias = _PRELOAD_ID_ALIASES.get(value, next((key for key, raw in _PRELOAD_ID_ALIASES.items() if raw == value), ""))
    return alias if alias in available else ""


def source_preferences(session, source_key, available_ids=None):
    _text(source_key, "來源 ID")
    preferences = next((item for item in session.sources if item.source_key == source_key), SourcePreferences(source_key))
    if available_ids is None:
        return preferences
    available = set(available_ids)
    return replace(preferences,
        preload_character_ids=tuple(dict.fromkeys(_available_character(value, available) or value for value in preferences.preload_character_ids)),
        last_character_id=_available_character(preferences.last_character_id, available) or preferences.last_character_id)


def ordered_preload(preferences, available_ids):
    """Last character first, then checked characters; never load every family."""
    preferences = _source_from_dict(asdict(preferences))
    available = set(available_ids)
    return tuple(dict.fromkeys(resolved for value in (preferences.last_character_id, *preferences.preload_character_ids)
                               if value and (resolved := _available_character(value, available))))


def new_character_state(wardrobe):
    slots = {}
    for slot in SLOTS + tuple(slot.id for slot in wardrobe.slots if slot.id in OPTIONAL_SLOTS):
        choice = wardrobe.default_outfit.get(slot, {"enabled": False, "item_id": None})
        slots[slot] = SlotState(choice["enabled"], choice["item_id"])
    return _character_from_dict(asdict(CharacterWardrobeState(wardrobe.character_id, slots, wardrobe.source_key)))


def restore_character_state(wardrobe, saved=None):
    default = new_character_state(wardrobe)
    if saved is None:
        return RestoreResult(default, None)
    saved = _character_from_dict(asdict(saved))
    if saved.character_id != wardrobe.character_id or saved.source_key not in ("", wardrobe.source_key):
        return RestoreResult(default, saved, ("保存狀態屬於其他角色或來源安裝。",), False)
    available = {slot.id: {item.id for item in slot.items} for slot in wardrobe.slots}
    result, missing = {}, []
    for slot in dict.fromkeys((*default.slots, *saved.slots)):
        if slot not in saved.slots:
            result[slot] = default.slots[slot]
            continue
        choice = saved.slots[slot]
        valid = available.get(slot, set())
        changes = {}
        if choice.item_id is not None and choice.item_id not in valid:
            missing.append(slot + ": " + choice.item_id)
            changes.update(enabled=False, default_active=False)
        if choice.has_previous and choice.previous_item_id is not None and choice.previous_item_id not in valid:
            missing.append(slot + "（此前選擇）: " + choice.previous_item_id)
            changes.update(previous_enabled=False)
        result[slot] = replace(choice, **changes)
    display = CharacterWardrobeState(saved.character_id, result, wardrobe.source_key)
    return RestoreResult(display, saved, tuple(missing), not missing)


def _change(state, slot, **changes):
    state = _character_from_dict(asdict(state))
    if slot not in state.slots:
        raise WardrobeStateError("不支援這個搭配部位。")
    values = dict(state.slots)
    values[slot] = _slot_from_dict(asdict(replace(values[slot], **changes)))
    return replace(state, slots=values)


def select_item(state, slot_id, item_id):
    if item_id is not None:
        _text(item_id, "時裝項目")
    return _change(state, slot_id, item_id=item_id, enabled=True, default_active=False,
                   previous_enabled=False, previous_item_id=None, has_previous=False)


def toggle_visible(state, slot_id):
    return _change(state, slot_id, enabled=not state.slots[slot_id].enabled, default_active=False)


def toggle_default(state, slot_id, default_choice):
    _keys(default_choice, {"enabled", "item_id"})
    slot = state.slots[slot_id]
    if slot.default_active:
        if not slot.has_previous:
            return state
        return _change(state, slot_id, enabled=slot.previous_enabled, item_id=slot.previous_item_id, default_active=False)
    return _change(state, slot_id, enabled=default_choice["enabled"], item_id=default_choice["item_id"],
        previous_enabled=slot.enabled, previous_item_id=slot.item_id, has_previous=True, default_active=True)


def set_browse(state, slot_id, page):
    return _change(state, slot_id, browse_page=page)


def to_outfit(state):
    state = _character_from_dict(asdict(state))
    return {slot: {"enabled": value.enabled, "item_id": value.item_id} for slot, value in state.slots.items()}


def to_render_outfit(wardrobe, state):
    """Safe view of missing-source state; never changes the saved selection."""
    outfit = to_outfit(state)
    result = {}
    for slot in wardrobe.slots:
        choice = outfit.get(slot.id, wardrobe.default_outfit.get(slot.id, {"enabled": False, "item_id": None}))
        if choice["item_id"] is not None and choice["item_id"] not in {item.id for item in slot.items}:
            choice = {"enabled": False, "item_id": None}
        result[slot.id] = dict(choice)
    return result


def new_wardrobe_preset(state, label=None, *, now=None):
    if label is None:
        label = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    return _preset_from_dict(asdict(WardrobePreset("wardrobe:" + uuid4().hex, label, state)))


def rename_wardrobe_preset(preset, label):
    return _preset_from_dict(asdict(replace(preset, label=label)))


def migrate_legacy_presets(session, library):
    """Read old presets without mutating or rewriting the actions library."""
    known = {preset.id for preset in session.wardrobe_presets}
    for preset in library.presets:
        if preset.id in known:
            continue
        extra = tuple(slot for slot in preset.outfit if slot in OPTIONAL_SLOTS)
        slots = {slot: SlotState(**preset.outfit.get(slot, {"enabled": False, "item_id": None}), default_active=False) for slot in SLOTS + extra}
        # Legacy presets have no source installation evidence. They remain
        # unbound until explicitly applied, never an automatic character state.
        state = CharacterWardrobeState(preset.character_id, slots)
        session = session.upsert_preset(WardrobePreset(preset.id, preset.label, state))
        known.add(preset.id)
    return session


def _session_dict(session):
    return {"format": "dfo-reader-wardrobe-session", "schema_version": SCHEMA_VERSION,
            "characters": [asdict(item) for item in session.characters],
            "wardrobe_presets": [asdict(item) for item in session.wardrobe_presets],
            "sources": [asdict(item) for item in session.sources],
            "pose_templates": [asdict(item) for item in session.pose_templates]}


def _session_from_dict(raw):
    raw = _keys(raw, {"format", "schema_version", "characters", "wardrobe_presets"}, {"sources", "pose_templates"})
    if raw["format"] != "dfo-reader-wardrobe-session" or type(raw["schema_version"]) is not int or raw["schema_version"] != SCHEMA_VERSION:
        raise WardrobeStateError("不支援這份搭配狀態格式或版本。")
    if not isinstance(raw["characters"], list) or not isinstance(raw["wardrobe_presets"], list):
        raise WardrobeStateError("角色狀態和搭配預設必須是陣列。")
    characters = tuple(_character_from_dict(item) for item in raw["characters"])
    presets = tuple(_preset_from_dict(item) for item in raw["wardrobe_presets"])
    if len({(item.source_key, item.character_id) for item in characters}) != len(characters) or len({item.id for item in presets}) != len(presets):
        raise WardrobeStateError("搭配狀態含重複的角色或預設。")
    if not isinstance(raw.get("sources", []), list):
        raise WardrobeStateError("來源偏好必須是陣列。")
    sources = tuple(_source_from_dict(item) for item in raw.get("sources", []))
    if len({item.source_key for item in sources}) != len(sources):
        raise WardrobeStateError("來源偏好含重複來源。")
    if not isinstance(raw.get("pose_templates", []), list) or len(raw.get("pose_templates", [])) > 4096:
        raise WardrobeStateError("姿勢專屬服裝必須是有界的清單。")
    templates = tuple(_pose_template_from_dict(item) for item in raw.get("pose_templates", []))
    if len({(item.state.source_key, item.state.character_id, item.job_id) for item in templates}) != len(templates):
        raise WardrobeStateError("姿勢專屬服裝含重複角色／職業。")
    return SessionState(characters, presets, sources, templates)


def _parse(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise WardrobeStateError("搭配狀態含重複欄位。")
            result[key] = value
        return result
    def invalid(value):
        raise WardrobeStateError("搭配狀態不可含非有限數值。")
    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


class SessionStateStore:
    """Atomic local JSON; malformed input or conflicts block all overwrites."""
    def __init__(self, path):
        self.path = Path(path)
        self._loaded = False
        self._digest = None
        self._blocked = None

    def _read(self):
        try:
            if not self.path.exists():
                return SessionState(), None
            if self.path.stat().st_size > MAX_BYTES:
                raise WardrobeStateError("搭配狀態檔過大。")
            data = self.path.read_bytes()
            return _session_from_dict(_parse(data)), hashlib.sha256(data).digest()
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            self._blocked = "搭配狀態讀取失敗，原檔已保留並停止覆寫：" + str(exc)
            raise SessionStoreError(self._blocked) from exc

    def load(self):
        result, digest = self._read()
        self._loaded, self._digest, self._blocked = True, digest, None
        return result

    def save(self, session):
        if self._blocked:
            raise SessionStoreError(self._blocked)
        try:
            validated = _session_from_dict(_session_dict(session))
            data = (json.dumps(_session_dict(validated), ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
            raise SessionStoreError("搭配狀態內容無效，未儲存：" + str(exc)) from exc
        if len(data) > MAX_BYTES:
            raise SessionStoreError("搭配狀態過大，未儲存。")
        temporary = None
        try:
            from .local_store_lock import local_store_lock
            with local_store_lock(self.path):
                _, current = self._read()
                if self._loaded and current != self._digest:
                    raise SessionStoreError("另一個視窗已修改搭配狀態，請重新載入；原檔未變更。")
                with tempfile.NamedTemporaryFile(mode="wb", prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent, delete=False) as handle:
                    temporary = handle.name
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                temporary = None
                self._loaded, self._digest = True, hashlib.sha256(data).digest()
        except OSError as exc:
            raise SessionStoreError("搭配狀態儲存失敗，原檔未被部分覆寫：" + str(exc)) from exc
        finally:
            if temporary:
                try:
                    Path(temporary).unlink()
                except OSError:
                    pass
