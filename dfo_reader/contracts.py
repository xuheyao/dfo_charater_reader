"""Qt-independent view model shared by the reader and desktop interface."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

@dataclass(frozen=True)
class Choice:
    id: str
    label: str
    kind: str = ""
    status: str = "unverified"
    available: bool = True
    detail: str = ""

@dataclass(frozen=True)
class Action:
    id: str
    label: str
    kind: str = "動作"
    available: bool = True
    detail: str = ""
    playback_status: str = "unverified"
    source_count: int = 0
    basic_changed: bool = False
    change_evidence: tuple[str, ...] = ()

@dataclass(frozen=True)
class Job:
    id: str
    label: str
    actions: tuple[Action, ...] = ()
    parent_job_id: str = ""
    variant_kind: str = ""
    preview_action_id: str = ""
    basic_demos_allowed: bool = True
    source_paths: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True)
class SkillIconRef:
    archive_id: str
    entry_name: str
    image_index: int
    pixel_sha256: str
    source_kind: str = "pixel_verified_native_icon"
    source_paths: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillNode:
    id: str
    label: str
    required_level: int | None = None
    level_text: str = ""
    skill_type: str = ""
    group_id: str = ""
    available: bool = True
    playback_status: str = "unverified"
    source_count: int = 0
    icon_ref: SkillIconRef | None = None
    source_row: int | None = None
    source_column: int | None = None
    prerequisites: tuple[str, ...] = ()
    source_paths: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True)
class SkillTree:
    character_id: str
    job_id: str
    nodes: tuple[SkillNode, ...] = ()
    groups: tuple[Choice, ...] = ()
    layout_source: str = "public_level_reconstruction"
    native_layout_verified: bool = False
    source_paths: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

@dataclass(frozen=True)
class Character:
    id: str
    label: str
    jobs: tuple[Job, ...] = ()
    loaded: bool = True

@dataclass(frozen=True)
class CatalogSnapshot:
    root: str
    characters: tuple[Character, ...]
    notes: tuple[str, ...] = ()
    source_key: str = ""
    loaded_character_ids: tuple[str, ...] = ()

@dataclass(frozen=True)
class WardrobeItem:
    """A real same-slot source item; suffix layers are kept together.

    Frame counts stay unknown until the selected IMG tables are opened. Masks
    and filename-prefixed alternatives are independent selectable source items.
    """
    id: str
    label: str
    archive_id: str
    entry_names: tuple[str, ...]
    source_paths: tuple[str, ...] = ()
    frame_count: int | None = None
    detail: str = ""
    source_code: str = ""
    style_id: str = ""
    color_id: int | None = None
    grouping_evidence: str = ""

@dataclass(frozen=True)
class WardrobeSlot:
    id: str
    label: str
    items: tuple[WardrobeItem, ...] = ()
    default_item_id: str | None = None

@dataclass(frozen=True)
class Wardrobe:
    character_id: str
    slots: tuple[WardrobeSlot, ...] = ()
    default_outfit: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    source_key: str = ""

@dataclass(frozen=True)
class PoseTable:
    id: str
    label: str
    frame_count: int
    archive_id: str = ""
    entry_name: str = ""
    source_paths: tuple[str, ...] = ()
    preview_only: bool = True
    notes: tuple[str, ...] = ()

@dataclass(frozen=True)
class ThumbnailCell:
    id: str
    label: str
    thumbnail: Any = None
    status: str = "ok"
    source_paths: tuple[str, ...] = ()
    image_index: int | None = None
    item_id: str | None = None
    group_id: str = ""
    color_id: int | None = None
    icon_kind: str = "component_fallback"
    notes: tuple[str, ...] = ()

@dataclass(frozen=True)
class ThumbnailPage:
    items: tuple[ThumbnailCell, ...]
    page: int
    page_size: int
    total_items: int
    total_rows: int
    total_pages: int
    notes: tuple[str, ...] = ()
    grouping_complete: bool = False

@dataclass(frozen=True)
class EffectReference:
    id: str
    label: str
    image_indices: tuple[int, ...]
    source_paths: tuple[str, ...]
    source_kind: str = "recorded_draw"
    sample_count: int = 0
    native_duration_ms: int | None = None

@dataclass(frozen=True)
class RenderTransform:
    """Draw the original crop at local offsets, scaled about Layer.x/y.

    With this optional state, Layer.x/y are the screen transform pivot. For a
    replay this is recorded canvas top-left + local pivot; offsets are crop
    coordinates minus that local pivot. The original fields stay in provenance.
    No scaled bitmap is made.
    Rotation/blend remain source attributes until their rendering is supported.
    """
    scale_x: float = 1.0
    scale_y: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    rgba: tuple[int, int, int, int] = (255, 255, 255, 255)
    rotation_raw: float = 0.0
    blend: int = 0

@dataclass
class Layer:
    name: str
    image: Any
    x: float = 0
    y: float = 0
    kind: str = "body"
    source: str = ""
    render_transform: RenderTransform | None = None
    image_size: tuple[int, int] | None = None
    preview_composition: str = ""
    preview_geometry: str = ""

@dataclass
class Frame:
    duration_ms: int | None
    source_index: int
    layers: tuple[Layer, ...] = ()
    image_index: int | None = None
    source_tick: int | None = None
    preview_duration_ms: int | None = None
    body_sheet_id: str = ""

    # Local source-referenced actions may retain many observed samples inside
    # one authored span. This index maps those samples to that local span.
    local_segment_index: int | None = None

@dataclass
class Clip:
    label: str
    frames: tuple[Frame, ...]
    duration_ms: int | None = None
    notes: tuple[str, ...] = ()
    source_paths: tuple[str, ...] = ()
    timing_source: str = "source"
    preview_frame_ms: int = 100
    sequence_source: str = "animation_script"
    variants: tuple[Choice, ...] = ()
    selected_variant: str = ""
    source_viewport: tuple[int, int, int, int] | None = None
    body_sheet_id: str = ""
    can_override_outfit: bool = False
    outfit_status: str = "unavailable"
    outfit_supported_slots: tuple[str, ...] = ()
    outfit_diagnostics: tuple[str, ...] = ()
    initial_sample_index: int = 0
