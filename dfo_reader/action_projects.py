"""Local, editable pose actions; game sources and their view models stay read-only.

Only references, indices and declared durations enter this library.  It never
serializes decoded images, original archive contents, or replay payloads.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Iterable, Mapping
from uuid import uuid4

from .keyframes import build_segments


SCHEMA_VERSION = 2
MAX_DURATION_MS = 86_400_000
MAX_SEGMENTS = 100_000
MAX_LIBRARY_BYTES = 128 * 1024 * 1024
_UNSET = object()


class ActionProjectError(ValueError):
    """A rejected edit leaves the original action intact."""


class LocalStoreError(ActionProjectError):
    """An unreadable or conflicting local library must not be overwritten."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _id(prefix: str) -> str:
    return prefix + ":" + uuid4().hex


def _text(value: Any, name: str, *, empty: bool = False, maximum: int = 4096) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > maximum:
        raise ActionProjectError(f"{name}必須是{'可空白的' if empty else '非空白的'}文字（最多 {maximum} 字）。")
    if any(ord(character) < 32 for character in value):
        raise ActionProjectError(f"{name}不可含有控制字元。")
    return value


def _integer(value: Any, name: str, *, maximum: int = 2**31 - 1, optional: bool = False) -> int | None:
    if optional and value is None:
        return None
    if type(value) is not int or not 0 <= value <= maximum:
        raise ActionProjectError(f"{name}必須是 0–{maximum:,} 的整數。")
    return value


def _name(value: str) -> str:
    return _text(value, "名稱", maximum=200).strip()


@dataclass(frozen=True)
class SourceClipRef:
    character_id: str
    job_id: str
    action_id: str
    variant_id: str = ""
    layer_filter: str = "all"
    outfit_json: str = ""
    hidden_tracks: tuple[str, ...] = ()
    clothes_visible: bool = True
    source_key: str = ""


@dataclass(frozen=True)
class ActionSegment:
    id: str
    image_index: int | None
    duration_ms: int
    body_sheet_id: str = ""
    source_ref: SourceClipRef | None = None
    source_first_sample: int | None = None
    source_last_sample: int | None = None
    source_duration_ms: int | None = None
    source_timing_source: str = ""
    source_sequence_source: str = ""
    duration_origin: str = "user"
    source_image_index: int | None = None
    index_origin: str = "user"
    source_indices: tuple[int, ...] = ()
    source_ticks: tuple[int | None, ...] = ()
    source_durations_ms: tuple[int | None, ...] = ()
    source_preview_durations_ms: tuple[int | None, ...] = ()
    source_paths: tuple[str, ...] = ()
    render_mode: str = "pose_index"


@dataclass(frozen=True)
class LocalAction:
    id: str
    label: str
    character_id: str
    segments: tuple[ActionSegment, ...] = ()
    body_sheet_id: str = ""
    source_ref: SourceClipRef | None = None
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    @property
    def duration_ms(self) -> int:
        return sum(segment.duration_ms for segment in self.segments)


@dataclass(frozen=True)
class SegmentClipboard:
    character_id: str
    segments: tuple[ActionSegment, ...]
    label: str = ""


@dataclass(frozen=True)
class OutfitPreset:
    id: str
    label: str
    character_id: str
    outfit: Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True)
class LocalLibrary:
    actions: tuple[LocalAction, ...] = ()
    presets: tuple[OutfitPreset, ...] = ()

    def upsert_action(self, action: LocalAction) -> LocalLibrary:
        validate_action(action)
        existing = [item for item in self.actions if item.id != action.id]
        position = next((index for index, item in enumerate(self.actions) if item.id == action.id), len(existing))
        existing.insert(position, action)
        return replace(self, actions=tuple(existing))

    def remove_action(self, action_id: str) -> LocalLibrary:
        if not any(action.id == action_id for action in self.actions):
            raise ActionProjectError("找不到要刪除的本機動作。")
        return replace(self, actions=tuple(action for action in self.actions if action.id != action_id))

    def upsert_preset(self, preset: OutfitPreset) -> LocalLibrary:
        # Take an owned copy, including nested slot dictionaries.
        preset = _preset_from_dict(asdict(preset))
        existing = [item for item in self.presets if item.id != preset.id]
        position = next((index for index, item in enumerate(self.presets) if item.id == preset.id), len(existing))
        existing.insert(position, preset)
        return replace(self, presets=tuple(existing))

    def remove_preset(self, preset_id: str) -> LocalLibrary:
        if not any(preset.id == preset_id for preset in self.presets):
            raise ActionProjectError("找不到要刪除的本機服裝預設。")
        return replace(self, presets=tuple(preset for preset in self.presets if preset.id != preset_id))


def _validate_ref(reference: SourceClipRef) -> None:
    if not isinstance(reference, SourceClipRef):
        raise ActionProjectError("來源動作參照格式不正確。")
    for name in ("character_id", "job_id", "action_id"):
        _text(getattr(reference, name), "來源 " + name)
    _text(reference.variant_id, "來源 variant_id", empty=True)
    if reference.layer_filter not in ("all", "character") or type(reference.clothes_visible) is not bool:
        raise ActionProjectError("來源圖層篩選必須是 all 或 character，服裝顯示必須是布林值。")
    _text(reference.source_key, "來源識別", empty=True, maximum=128)
    _text(reference.outfit_json, "來源套裝參照", empty=True, maximum=65536)
    if reference.outfit_json:
        try:
            outfit = json.loads(reference.outfit_json)
        except (ValueError, TypeError) as exc:
            raise ActionProjectError("來源套裝參照格式不完整。") from exc
        if not isinstance(outfit, dict) or len(outfit) > 32:
            raise ActionProjectError("來源套裝參照必須是部位選擇。")
        for slot, choice in outfit.items():
            _text(slot, "套裝部位", maximum=128)
            if not isinstance(choice, dict) or set(choice) != {"enabled", "item_id"} or type(choice["enabled"]) is not bool:
                raise ActionProjectError("來源套裝只可儲存部位、顯示與物件參照。")
            if choice["item_id"] is not None:
                _text(choice["item_id"], "套裝物件參照")
    if not isinstance(reference.hidden_tracks, tuple) or len(reference.hidden_tracks) > 4096:
        raise ActionProjectError("隱藏軌道參照必須是有界陣列。")
    for key in reference.hidden_tracks:
        _text(key, "軌道參照", maximum=8192)


def _validate_segment(segment: ActionSegment, character_id: str) -> None:
    if not isinstance(segment, ActionSegment):
        raise ActionProjectError("片段格式不正確。")
    _text(segment.id, "片段 ID", maximum=128)
    _text(segment.body_sheet_id, "身體圖片表 ID", empty=True)
    _integer(segment.image_index, "圖片索引", optional=True)
    _integer(segment.duration_ms, "片段持續時間", maximum=MAX_DURATION_MS)
    _integer(segment.source_image_index, "來源圖片索引", optional=True)
    _integer(segment.source_duration_ms, "來源持續時間", maximum=MAX_DURATION_MS, optional=True)
    if segment.duration_origin not in ("source", "preview", "user"):
        raise ActionProjectError("片段時長來源必須是 source、preview 或 user。")
    if segment.index_origin not in ("source", "user"):
        raise ActionProjectError("圖片索引來源必須是 source 或 user。")
    if segment.render_mode not in ("pose_index", "source_samples"):
        raise ActionProjectError("不支援這個本機片段的重建方式。")
    if segment.render_mode == "source_samples" and (segment.source_ref is None or segment.source_ref.layer_filter != "character"):
        raise ActionProjectError("來源取樣重建必須保留角色限定的來源參照。")
    _text(segment.source_timing_source, "來源時間基準", empty=True)
    _text(segment.source_sequence_source, "來源序列種類", empty=True)
    for name in ("source_indices", "source_ticks", "source_durations_ms", "source_preview_durations_ms", "source_paths"):
        if not isinstance(getattr(segment, name), tuple):
            raise ActionProjectError("來源樣本與路徑必須使用不可變的陣列參照。")
    for path in segment.source_paths:
        _text(path, "來源路徑")
    if segment.source_ref is None:
        if (segment.source_first_sample is not None or segment.source_last_sample is not None
                or segment.source_duration_ms is not None or segment.source_indices or segment.source_ticks
                or segment.source_durations_ms or segment.source_preview_durations_ms):
            raise ActionProjectError("來源樣本資料必須保留其來源動作參照。")
        if segment.duration_origin != "user" or segment.index_origin != "user":
            raise ActionProjectError("手動建立的片段必須標示為本機使用者資料。")
        return
    _validate_ref(segment.source_ref)
    if segment.source_ref.character_id != character_id:
        raise ActionProjectError("片段的來源角色與本機動作不相容。")
    first = _integer(segment.source_first_sample, "來源首樣本")
    last = _integer(segment.source_last_sample, "來源末樣本")
    if last < first:
        raise ActionProjectError("來源樣本範圍倒置。")
    count = last - first + 1
    for name in ("source_indices", "source_ticks", "source_durations_ms", "source_preview_durations_ms"):
        values = getattr(segment, name)
        if not isinstance(values, tuple) or len(values) != count:
            raise ActionProjectError("每個來源樣本的索引、tick 與原始時長都必須完整保留。")
        for value in values:
            _integer(value, name, optional=name != "source_indices")
    exact = (sum(segment.source_durations_ms)
             if all(value is not None for value in segment.source_durations_ms) else None)
    if exact != segment.source_duration_ms:
        raise ActionProjectError("來源時長與原樣本不一致；未知的來源時長不可改成原生毫秒。")
    if segment.duration_origin == "source" and segment.duration_ms != exact:
        raise ActionProjectError("編輯後的片段時長必須標示為使用者時長。")


def validate_action(action: LocalAction, image_counts: Mapping[str, int] | None = None) -> None:
    if not isinstance(action, LocalAction):
        raise ActionProjectError("只能編輯本機動作；請先以 Ctrl+D 建立副本。")
    _text(action.id, "本機動作 ID", maximum=128)
    _name(action.label)
    _text(action.character_id, "角色 ID")
    _text(action.body_sheet_id, "身體圖片表 ID", empty=True)
    _text(action.created_at, "建立時間")
    _text(action.updated_at, "修改時間")
    if action.source_ref is not None:
        _validate_ref(action.source_ref)
        if action.source_ref.character_id != action.character_id:
            raise ActionProjectError("動作的來源角色不相容。")
    if not isinstance(action.segments, tuple) or len(action.segments) > MAX_SEGMENTS:
        raise ActionProjectError(f"本機動作最多可有 {MAX_SEGMENTS:,} 個片段。")
    ids = set()
    for segment in action.segments:
        _validate_segment(segment, action.character_id)
        if segment.id in ids:
            raise ActionProjectError("本機動作有重複的片段 ID。")
        ids.add(segment.id)
        if segment.render_mode == "pose_index" and segment.image_index is not None and not (segment.body_sheet_id or action.body_sheet_id):
            raise ActionProjectError("片段尚未確認身體圖片表；請先選擇目前角色的原始圖片表。")
        if image_counts is not None and segment.image_index is not None and segment.render_mode == "pose_index":
            sheet = segment.body_sheet_id or action.body_sheet_id
            if sheet not in image_counts:
                raise ActionProjectError("片段的身體圖片表不屬於目前角色，或目前來源中已不存在。")
            count = _integer(image_counts[sheet], "圖片表數量")
            if segment.image_index >= count:
                raise ActionProjectError(f"圖片索引 {segment.image_index} 超出此表範圍（0–{count - 1}）。")


def new_action(character_id: str, label: str, body_sheet_id: str = "",
               source_ref: SourceClipRef | None = None) -> LocalAction:
    action = LocalAction(_id("local"), _name(label), character_id, body_sheet_id=body_sheet_id, source_ref=source_ref)
    validate_action(action)
    return action


def rename_action(action: LocalAction, label: str) -> LocalAction:
    validate_action(action)
    return replace(action, label=_name(label), updated_at=_now())


def duplicate_action(action: LocalAction, label: str | None = None) -> LocalAction:
    """Copy a local action without replacing its original source ancestry."""
    validate_action(action)
    now = _now()
    return replace(action, id=_id("local"), label=_name(label or action.label + " 副本"),
                   segments=tuple(replace(segment, id=_id("segment")) for segment in action.segments),
                   created_at=now, updated_at=now)


def _value(item: Any, name: str, default: Any = None) -> Any:
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


def _display_duration(frame: Any, fallback_ms: int) -> int:
    duration = _value(frame, "duration_ms")
    if duration is None:
        duration = _value(frame, "preview_duration_ms")
    return int(fallback_ms if duration is None else duration)


def duplicate_clip(clip: Any, source_ref: SourceClipRef, label: str | None = None,
                   *, body_sheet_id: str = "", render_mode: str = "pose_index") -> LocalAction:
    """Duplicate visible pose spans, retaining every original sample's timing.

    This is a local body-pose edit, not a claim to duplicate a replay's effects,
    movement, script logic or original authoring keyframes.
    """
    _validate_ref(source_ref)
    frames = tuple(_value(clip, "frames", ()))
    fallback = _value(clip, "preview_frame_ms", 100)
    _integer(fallback, "預覽時長", maximum=MAX_DURATION_MS)
    durations = [_display_duration(frame, fallback) for frame in frames]
    sequence_source = _value(clip, "sequence_source", "")
    timing_source = _value(clip, "timing_source", "")
    spans = build_segments(frames, durations, recorded=sequence_source == "client_replay",
                           image_sheet=sequence_source in ("image_sheet", "candidate_image_sheet"))
    result = []
    for span in spans:
        samples = frames[span.first_sample:span.last_sample + 1]
        representative = samples[0]
        body_layers = [layer for layer in _value(representative, "layers", ())
                       if _value(layer, "kind", "body") == "body"]
        image_index = _value(representative, "image_index")
        # A missing/ambiguous/offscreen replay body is an explicit gap.  Effect
        # sheet indices must never be relabelled as character body indices.
        if not body_layers or span.kind in ("no_body", "unverified_body"):
            image_index = None
        original_durations = tuple(_value(frame, "duration_ms") for frame in samples)
        exact = sum(original_durations) if all(value is not None for value in original_durations) else None
        sheet = (_value(representative, "body_sheet_id", "") or body_sheet_id
                 or _value(clip, "body_sheet_id", ""))
        result.append(ActionSegment(
            _id("segment"), image_index, span.duration_ms, sheet, source_ref,
            span.first_sample, span.last_sample, exact, timing_source, sequence_source,
            "source" if exact is not None else "preview", image_index, "source",
            tuple(_value(frame, "source_index", span.first_sample + index) for index, frame in enumerate(samples)),
            tuple(_value(frame, "source_tick") for frame in samples), original_durations,
            tuple(_value(frame, "preview_duration_ms") for frame in samples),
            tuple(_value(clip, "source_paths", ())),
            render_mode=render_mode,
        ))
    action = new_action(source_ref.character_id, label or str(_value(clip, "label", "動作")) + " 副本",
                        body_sheet_id or next((segment.body_sheet_id for segment in result if segment.body_sheet_id), ""), source_ref)
    action = replace(action, segments=tuple(result))
    validate_action(action)
    return action


def layer_track_key(layer: Any) -> str:
    """Stable source-table track identity shared by renderer and local refs."""
    return str(_value(layer, "kind", "body")) + "|" + str(_value(layer, "source", "")).partition("#IMG")[0]


def is_character_layer(layer: Any) -> bool:
    # Reviewed transformed actors have a render role of body/clothes while
    # their original source role remains in provenance. Glow-only effects do
    # not enter character copies merely because they sit beside the actor.
    return _value(layer, "kind", "body") in ("body", "clothes")


def character_layers(frame: Any, reference: SourceClipRef) -> tuple[Any, ...]:
    hidden = set(reference.hidden_tracks)
    return tuple(layer for layer in _value(frame, "layers", ()) if is_character_layer(layer)
                 and (reference.clothes_visible or _value(layer, "kind", "body") != "clothes")
                 and layer_track_key(layer) not in hidden)


def duplicate_character_clip(clip: Any, source_ref: SourceClipRef, selected_indices=None, *, label=None,
                             outfit=None, hidden_tracks=(), clothes_visible=True, source_key="") -> LocalAction:
    """Copy reversible selected spans as character-only source references.

    No images, modified source coordinates or invented body-table indices are
    saved. Original native/unknown/preview time arrays stay in each segment.
    """
    _validate_ref(source_ref)
    if outfit is not None and not isinstance(outfit, dict):
        raise ActionProjectError("角色複製的套裝必須是來源物件參照。")
    reference = replace(source_ref, layer_filter="character",
        outfit_json=json.dumps(outfit, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if outfit is not None else source_ref.outfit_json,
        hidden_tracks=tuple(hidden_tracks), clothes_visible=clothes_visible, source_key=source_key or source_ref.source_key)
    _validate_ref(reference)
    # A copied local reference keeps its original source ancestry instead of
    # pointing back to a local-action ID that the source catalog cannot load.
    existing = _value(clip, "_local_action_segments", ())
    if existing:
        chosen = _selection(len(existing), selected_indices) if selected_indices else tuple(range(len(existing)))
        segments = []
        for index in chosen:
            old = existing[index]
            old_ref = old.source_ref
            new_ref = replace(reference, character_id=old_ref.character_id, job_id=old_ref.job_id,
                action_id=old_ref.action_id, variant_id=old_ref.variant_id) if old_ref else None
            segments.append(replace(old, id=_id("segment"), source_ref=new_ref))
        action = new_action(reference.character_id, label or str(_value(clip, "label", "動作")) + " · 角色",
                            _value(clip, "body_sheet_id", ""), reference)
        result = replace(action, segments=tuple(segments))
        validate_action(result)
        return result
    action = duplicate_clip(clip, reference, label or str(_value(clip, "label", "動作")) + " · 角色", render_mode="source_samples")
    chosen = _selection(len(action.segments), selected_indices) if selected_indices else tuple(range(len(action.segments)))
    frames = tuple(_value(clip, "frames", ()))
    result_segments = []
    for index in chosen:
        segment = action.segments[index]
        character_sources = {str(_value(layer, "source", "")).partition("#IMG")[0]
            for frame in frames[segment.source_first_sample:segment.source_last_sample + 1]
            for layer in character_layers(frame, reference)}
        paths = tuple(path for path in segment.source_paths if "::" not in path or path in character_sources)
        result_segments.append(replace(segment, source_paths=paths))
    result = replace(action, segments=tuple(result_segments))
    validate_action(result)
    return result


def with_character_outfit(action: LocalAction, outfit: dict) -> LocalAction:
    """Explicit local wardrobe edit updates saved source references only."""
    validate_action(action)
    encoded = json.dumps(outfit, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    def changed(reference):
        if reference is None:
            return None
        result = replace(reference, outfit_json=encoded)
        _validate_ref(result)
        return result
    result = replace(action, source_ref=changed(action.source_ref),
        segments=tuple(replace(segment, source_ref=changed(segment.source_ref))
                       if segment.render_mode == "source_samples" else segment for segment in action.segments), updated_at=_now())
    validate_action(result)
    return result


def _selection(length: int, indices: Iterable[int]) -> tuple[int, ...]:
    try:
        selected = tuple(indices)
    except TypeError as exc:
        raise ActionProjectError("請先選擇時間軸片段。") from exc
    if not selected:
        raise ActionProjectError("請先選擇時間軸片段。")
    if any(type(index) is not int or not 0 <= index < length for index in selected):
        raise ActionProjectError("選取的片段已不存在，請重新選取。")
    return tuple(sorted(set(selected)))


def copy_segments(action: LocalAction, indices: Iterable[int]) -> SegmentClipboard:
    validate_action(action)
    selected = _selection(len(action.segments), indices)
    # All segment fields are immutable scalar values or immutable tuples/refs.
    segments = tuple(replace(action.segments[index], body_sheet_id=action.segments[index].body_sheet_id or action.body_sheet_id)
                     for index in selected)
    return SegmentClipboard(action.character_id, segments, action.label)


def copy_clip_segments(clip: Any, source_ref: SourceClipRef, indices: Iterable[int],
                       *, body_sheet_id: str = "") -> SegmentClipboard:
    return copy_segments(duplicate_clip(clip, source_ref, body_sheet_id=body_sheet_id), indices)


def _insert_at(action: LocalAction, after_index: int | None) -> int:
    if after_index is None:
        return len(action.segments)
    if type(after_index) is not int or not -1 <= after_index < len(action.segments):
        raise ActionProjectError("插入位置已不存在，請重新選取；不會覆蓋任何片段。")
    return after_index + 1


def paste_segments(action: LocalAction, clipboard: SegmentClipboard, after_index: int | None = None,
                   *, image_counts: Mapping[str, int] | None = None) -> LocalAction:
    validate_action(action)
    if not isinstance(clipboard, SegmentClipboard) or not clipboard.segments:
        raise ActionProjectError("剪貼簿沒有可插入的動作片段。")
    if clipboard.character_id != action.character_id:
        raise ActionProjectError("片段屬於另一個角色，身體圖片索引不相容；本機動作沒有變更。")
    insertion = _insert_at(action, after_index)
    incoming = tuple(replace(segment, id=_id("segment")) for segment in clipboard.segments)
    result = replace(action, segments=action.segments[:insertion] + incoming + action.segments[insertion:], updated_at=_now())
    validate_action(result, image_counts)
    return result


def delete_segments(action: LocalAction, indices: Iterable[int]) -> LocalAction:
    validate_action(action)
    selected = set(_selection(len(action.segments), indices))
    return replace(action, segments=tuple(segment for index, segment in enumerate(action.segments) if index not in selected), updated_at=_now())


def update_segment(action: LocalAction, index: int, *, image_index: Any = _UNSET,
                   duration_ms: Any = _UNSET, body_sheet_id: Any = _UNSET,
                   image_count: int | None = None) -> LocalAction:
    validate_action(action)
    _selection(len(action.segments), (index,))
    changes = {}
    if image_index is not _UNSET:
        if action.segments[index].render_mode == "source_samples":
            raise ActionProjectError("角色來源片段保留原始取樣與變形；請另建姿勢片段後編輯圖片索引。")
        _integer(image_index, "圖片索引", optional=True)
        changes.update(image_index=image_index, index_origin="user")
    if body_sheet_id is not _UNSET:
        if action.segments[index].render_mode == "source_samples":
            raise ActionProjectError("角色來源片段的身體來源由原始錄製與套裝參照決定。")
        changes.update(body_sheet_id=_text(body_sheet_id, "身體圖片表 ID", empty=True), index_origin="user")
    if duration_ms is not _UNSET:
        _integer(duration_ms, "片段持續時間", maximum=MAX_DURATION_MS)
        changes.update(duration_ms=duration_ms, duration_origin="user")
    segment = replace(action.segments[index], **changes)
    if image_count is not None and segment.image_index is not None:
        _integer(image_count, "圖片表數量")
        if segment.image_index >= image_count:
            raise ActionProjectError(f"圖片索引 {segment.image_index} 超出此表範圍（0–{image_count - 1}）。")
    result = replace(action, segments=action.segments[:index] + (segment,) + action.segments[index + 1:], updated_at=_now())
    validate_action(result)
    return result


def insert_pose(action: LocalAction, body_sheet_id: str, image_index: int | None,
                duration_ms: int = 100, after_index: int | None = None,
                *, image_count: int | None = None) -> LocalAction:
    validate_action(action)
    segment = ActionSegment(_id("segment"), image_index, duration_ms, body_sheet_id)
    if image_count is not None:
        _integer(image_count, "圖片表數量")
        _integer(image_index, "圖片索引", optional=True)
        if image_index is not None and image_index >= image_count:
            raise ActionProjectError(f"圖片索引 {image_index} 超出此表範圍（0–{image_count - 1}）。")
    return paste_segments(action, SegmentClipboard(action.character_id, (segment,)), after_index)


def local_action_to_definition(action: LocalAction) -> dict[str, Any]:
    validate_action(action)
    return {
        "id": action.id, "label": action.label, "body_sheet_id": action.body_sheet_id,
        "frames": [{"image_index": segment.image_index, "duration_ms": segment.duration_ms,
                    "body_sheet_id": segment.body_sheet_id or action.body_sheet_id,
                    "segment_id": segment.id, "provenance": _segment_dict(segment)}
                   for segment in action.segments],
        "source_ref": asdict(action.source_ref) if action.source_ref else None,
        "notes": ["本機片段保留各自的姿勢或角色限定來源重建方式；來源角色取樣保留位移／變形，特效與技能邏輯未複製。",
                  "本機時長不代表原始 ANI DELAY；原始未知時長及來源樣本範圍另存於本機工程參照。"],
    }


def new_outfit_preset(character_id: str, label: str, outfit: Mapping[str, Mapping[str, Any]]) -> OutfitPreset:
    return _preset_from_dict({"id": _id("outfit"), "label": _name(label), "character_id": character_id, "outfit": outfit})


def _keys(raw: Any, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(raw, dict) or not required <= raw.keys() or raw.keys() - required - optional:
        raise ActionProjectError("本機工程欄位不完整或含有不支援的欄位。")
    return raw


def _ref_from_dict(raw: Any) -> SourceClipRef | None:
    if raw is None:
        return None
    raw = dict(_keys(raw, {"character_id", "job_id", "action_id"},
        {"variant_id", "layer_filter", "outfit_json", "hidden_tracks", "clothes_visible", "source_key"}))
    hidden = raw.get("hidden_tracks", ())
    if not isinstance(hidden, (tuple, list)):
        raise ActionProjectError("來源軌道參照必須是陣列。")
    raw["hidden_tracks"] = tuple(hidden)
    result = SourceClipRef(**raw)
    _validate_ref(result)
    return result


def _segment_dict(segment: ActionSegment) -> dict[str, Any]:
    return asdict(segment)


def _segment_from_dict(raw: Any) -> ActionSegment:
    fields = set(ActionSegment.__dataclass_fields__)
    raw = dict(_keys(raw, {"id", "image_index", "duration_ms"}, fields - {"id", "image_index", "duration_ms"}))
    raw["source_ref"] = _ref_from_dict(raw.get("source_ref"))
    for name in ("source_indices", "source_ticks", "source_durations_ms", "source_preview_durations_ms", "source_paths"):
        values = raw.get(name, ())
        if not isinstance(values, (tuple, list)):
            raise ActionProjectError("本機工程的來源樣本欄位必須是陣列。")
        raw[name] = tuple(values)
    return ActionSegment(**raw)


def _action_from_dict(raw: Any) -> LocalAction:
    fields = set(LocalAction.__dataclass_fields__)
    raw = dict(_keys(raw, {"id", "label", "character_id", "segments"}, fields - {"id", "label", "character_id", "segments"}))
    if not isinstance(raw["segments"], (list, tuple)) or len(raw["segments"]) > MAX_SEGMENTS:
        raise ActionProjectError("本機工程片段陣列過大或格式不正確。")
    raw["segments"] = tuple(_segment_from_dict(segment) for segment in raw["segments"])
    raw["source_ref"] = _ref_from_dict(raw.get("source_ref"))
    result = LocalAction(**raw)
    validate_action(result)
    return result


def _preset_from_dict(raw: Any) -> OutfitPreset:
    raw = _keys(raw, {"id", "label", "character_id", "outfit"})
    _text(raw["id"], "服裝預設 ID", maximum=128)
    _name(raw["label"])
    _text(raw["character_id"], "角色 ID")
    if not isinstance(raw["outfit"], Mapping) or len(raw["outfit"]) > 100:
        raise ActionProjectError("服裝預設槽位格式不正確。")
    outfit = {}
    for slot, selection in raw["outfit"].items():
        _text(slot, "服裝槽位", maximum=128)
        selection = _keys(dict(selection) if isinstance(selection, Mapping) else selection, {"enabled", "item_id"})
        if type(selection["enabled"]) is not bool:
            raise ActionProjectError("服裝槽位 enabled 必須是布林值。")
        if selection["item_id"] is not None:
            _text(selection["item_id"], "服裝項目 ID")
        outfit[slot] = {"enabled": selection["enabled"], "item_id": selection["item_id"]}
    return OutfitPreset(raw["id"], _name(raw["label"]), raw["character_id"], outfit)


def _library_dict(library: LocalLibrary) -> dict[str, Any]:
    if not isinstance(library, LocalLibrary):
        raise ActionProjectError("本機資料庫格式不正確。")
    return {"format": "dfo-reader-local-library", "schema_version": SCHEMA_VERSION,
            "actions": [asdict(action) for action in library.actions],
            "presets": [asdict(preset) for preset in library.presets]}


def _library_from_dict(raw: Any) -> LocalLibrary:
    raw = _keys(raw, {"format", "schema_version", "actions", "presets"})
    if raw["format"] != "dfo-reader-local-library" or type(raw["schema_version"]) is not int or raw["schema_version"] not in (1, SCHEMA_VERSION):
        raise ActionProjectError("不支援此本機工程格式或版本，原檔未變更。")
    if not isinstance(raw["actions"], list) or not isinstance(raw["presets"], list):
        raise ActionProjectError("本機工程的動作與服裝預設必須是陣列。")
    actions = tuple(_action_from_dict(action) for action in raw["actions"])
    presets = tuple(_preset_from_dict(preset) for preset in raw["presets"])
    if len({action.id for action in actions}) != len(actions) or len({preset.id for preset in presets}) != len(presets):
        raise ActionProjectError("本機工程含有重複的動作或預設 ID。")
    return LocalLibrary(actions, presets)


def _parse_json(data: bytes | str) -> Any:
    def reject_constant(value: str) -> None:
        raise ActionProjectError("本機工程不可含有非有限數值。")
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ActionProjectError("本機工程含有重複的 JSON 欄位。")
            result[key] = value
        return result
    return json.loads(data, parse_constant=reject_constant, object_pairs_hook=unique_keys)


def clipboard_to_json(clipboard: SegmentClipboard) -> str:
    if not isinstance(clipboard, SegmentClipboard) or not clipboard.segments:
        raise ActionProjectError("沒有可複製的片段。")
    _text(clipboard.character_id, "角色 ID")
    for segment in clipboard.segments:
        _validate_segment(segment, clipboard.character_id)
    return json.dumps({"format": "dfo-reader-action-segments", "schema_version": SCHEMA_VERSION,
                       "character_id": clipboard.character_id, "label": clipboard.label,
                       "segments": [_segment_dict(segment) for segment in clipboard.segments]}, ensure_ascii=False, allow_nan=False)


def clipboard_from_json(data: str) -> SegmentClipboard:
    try:
        if not isinstance(data, str) or len(data.encode("utf-8")) > MAX_LIBRARY_BYTES:
            raise ActionProjectError("剪貼簿內容過大或格式不正確。")
        raw = _keys(_parse_json(data), {"format", "schema_version", "character_id", "label", "segments"})
        if raw["format"] != "dfo-reader-action-segments" or type(raw["schema_version"]) is not int or raw["schema_version"] not in (1, SCHEMA_VERSION):
            raise ActionProjectError("剪貼簿不是支援的 DFO 動作片段格式。")
        _text(raw["character_id"], "角色 ID")
        _text(raw["label"], "剪貼來源名稱", empty=True)
        if not isinstance(raw["segments"], list) or not 0 < len(raw["segments"]) <= MAX_SEGMENTS:
            raise ActionProjectError("剪貼簿沒有可用的片段陣列。")
        result = SegmentClipboard(raw["character_id"], tuple(_segment_from_dict(segment) for segment in raw["segments"]), raw["label"])
        for segment in result.segments:
            _validate_segment(segment, result.character_id)
        return result
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ActionProjectError(f"無法讀取剪貼的動作片段：{exc}") from exc


class LocalLibraryStore:
    """Versioned JSON with atomic replacement and corruption/conflict refusal."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._loaded = False
        self._digest: bytes | None = None
        self._blocked: str | None = None

    def _read(self) -> tuple[LocalLibrary, bytes | None]:
        try:
            if not self.path.exists():
                return LocalLibrary(), None
            if self.path.stat().st_size > MAX_LIBRARY_BYTES:
                raise ActionProjectError("本機工程超過安全讀取大小。")
            data = self.path.read_bytes()
            library = _library_from_dict(_parse_json(data))
            return library, hashlib.sha256(data).digest()
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            self._blocked = f"本機工程讀取失敗，已保留原檔且停止覆寫：{self.path}；{exc}"
            raise LocalStoreError(self._blocked) from exc

    def load(self) -> LocalLibrary:
        library, digest = self._read()
        self._loaded, self._digest, self._blocked = True, digest, None
        return library

    def save(self, library: LocalLibrary) -> None:
        if self._blocked:
            raise LocalStoreError(self._blocked)
        # Revalidate typed objects as well as disk JSON before any file mutation.
        try:
            validated = _library_from_dict(_library_dict(library))
            data = (json.dumps(_library_dict(validated), ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise LocalStoreError(f"本機工程內容無效，未儲存：{exc}") from exc
        if len(data) > MAX_LIBRARY_BYTES:
            raise LocalStoreError("本機工程過大，未儲存。")
        temporary: str | None = None
        try:
            from .local_store_lock import local_store_lock
            with local_store_lock(self.path):
                _, current_digest = self._read()
                if self._loaded and current_digest != self._digest:
                    raise LocalStoreError("本機工程已被另一個視窗或程式變更；請重新載入後再儲存，原檔未變更。")
                with tempfile.NamedTemporaryFile(mode="wb", prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent, delete=False) as handle:
                    temporary = handle.name
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                temporary = None
                self._loaded, self._digest = True, hashlib.sha256(data).digest()
        except OSError as exc:
            raise LocalStoreError(f"無法儲存本機工程，原檔未被部分覆寫：{exc}") from exc
        finally:
            if temporary is not None:
                try:
                    Path(temporary).unlink()
                except OSError:
                    pass
