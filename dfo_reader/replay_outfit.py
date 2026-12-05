"""Pure render-overlay planning for unambiguous recorded avatar actors.

The original replay objects stay immutable. Retained FX, scene, weapon and
growtype draws keep their original order and state; selected avatar components
are anchored among the corresponding source actor's ordered clothing draws.
"""
from __future__ import annotations
from dataclasses import dataclass, replace
import re

from .wardrobe import _LAYER_WEIGHTS, layer_weight

AVATAR_SLOTS = ("skin", "shoes", "pants", "coat", "belt", "neck", "face", "hair", "cap")


@dataclass(frozen=True)
class OverlayComponent:
    slot: str
    image_path: str
    archive_id: str
    item_id: str = ""


@dataclass(frozen=True)
class RenderDraw:
    source: object
    archive_id: str = ""
    slot: str = ""
    original_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class OverlayPlan:
    frames: tuple[tuple[RenderDraw, ...], ...]
    supported: bool
    applied_samples: tuple[int, ...] = ()
    uncovered_samples: tuple[int, ...] = ()
    diagnostics: tuple[str, ...] = ()


def avatar_slot(path):
    match = re.search(r"/avatar/([^/]+)/", path.replace("\\", "/").casefold())
    return match.group(1) if match and match.group(1) in AVATAR_SLOTS else ""


def actor_key(draw):
    return (draw.image_index, draw.x + draw.origin_x, draw.y + draw.origin_y,
            draw.scale_x, draw.scale_y, draw.rotation, draw.rgba, draw.blend,
            draw.state_pushes, draw.shader, draw.flags)


def source_weight(draw):
    slot = avatar_slot(draw.image_path)
    if slot:
        if slot == "skin":
            return 50
        match = re.search(r"(shoes|belt|pants|coat|neck|face|cap|hair)\d+([a-z])([0-9]?)(?:_.*)?\.img$", draw.image_path, re.I)
        if match and match.group(1).casefold() + "_" + match.group(2).casefold() in _LAYER_WEIGHTS:
            return layer_weight(draw.image_path, slot)[0]
        return None
    if "/weapon/" in draw.image_path.casefold():
        match = re.search(r"\d+([a-z])(?:\d*)\.img$", draw.image_path, re.I)
        if match:
            return layer_weight("weapon0000" + match.group(1) + ".img", "weapon")[0]
    return None


def plan_overlay(replay, expected_body_prefix, *, components=(), enabled_slots=(),
                 apply=False, validate=None, progress=None, disabled_reason="", match_avatar=None):
    """Plan only same-pose actors; validate returns (visible, error_message).

    A frame with ambiguous actor identity or unpaired avatar layers stays fully
    original. A differing component index may pair only through caller-provided
    exact original-IMG evidence and one otherwise identical actor. New clothing
    never moves or rewrites retained source draws.
    """
    originals = tuple(tuple(RenderDraw(draw) for draw in frame.layers) for frame in replay.frames)
    body_paths = {draw.image_path for frame in replay.frames for draw in frame.layers
                  if draw.role == "body" and avatar_slot(draw.image_path) == "skin"}
    if disabled_reason or len(body_paths) != 1 or not next(iter(body_paths), "").casefold().startswith(expected_body_prefix.casefold()):
        reason = disabled_reason or ("錄製沒有唯一、同角色的 avatar/skin 身體來源；未猜測替換對象。來源："
                                     + ("、".join(sorted(body_paths)) or "沒有 avatar/skin draw"))
        return OverlayPlan(originals, False, diagnostics=(reason,))
    body_path = next(iter(body_paths))
    by_slot = {slot: tuple(component for component in components if component.slot == slot) for slot in AVATAR_SLOTS}
    enabled_slots = set(enabled_slots)
    result, applied, uncovered, notes = [], [], [], []
    eligible_found = False
    for sample, frame in enumerate(replay.frames):
        if progress and sample % 16 == 0:
            progress(f"核對錄製換裝對象 {sample + 1}/{len(replay.frames)}…")
        bodies, avatars, groups = {}, {}, {}
        for index, draw in enumerate(frame.layers):
            key = actor_key(draw)
            if draw.role == "body" and draw.image_path == body_path:
                bodies.setdefault(key, []).append((index, draw))
        actor_bodies = {}
        for key, values in bodies.items():
            actor_bodies.setdefault(key[1:], []).extend(values)
        bad = next(("同一變形群有多個身體，無法唯一配對" for values in bodies.values() if len(values) != 1), "")
        # Capability means a unique source actor can be checked. Garment-index
        # proof and selected-component validation still decide actual coverage.
        if bodies and not bad:
            eligible_found = True
        for index, draw in enumerate(frame.layers):
            key = actor_key(draw)
            if draw.role == "clothes" and avatar_slot(draw.image_path):
                if key not in bodies and match_avatar is not None and not bad:
                    possible = actor_bodies.get(key[1:], ())
                    if len(possible) == 1:
                        body = possible[0][1]
                        same_coordinates = all(getattr(draw, field) == getattr(body, field)
                                               for field in ("x", "y", "origin_x", "origin_y"))
                        if draw.image_index != body.image_index and same_coordinates and match_avatar(draw, body):
                            key = actor_key(body)
                avatars.setdefault(key, []).append((index, draw))
            if draw.role in ("body", "clothes"):
                groups.setdefault(key, []).append((index, draw))
        bad = bad or next(("同一變形群有多個身體，無法唯一配對" for values in bodies.values() if len(values) != 1), "")
        if not bad and any(key not in bodies for key in avatars):
            bad = "有 avatar 服裝沒有相同姿勢索引／變形的身體對應"
        for key in bodies:
            values = avatars.get(key, ())
            paths = [draw.image_path for index, draw in values]
            weights = [source_weight(draw) for index, draw in groups[key] if source_weight(draw) is not None]
            if any(source_weight(draw) is None for index, draw in values):
                bad = "avatar 來源後綴沒有可核對的部件排序"
                break
            if len(paths) != len(set(paths)) or weights != sorted(weights):
                bad = "來源服裝有重複或非單調層序，未猜測新部件排序"
                break
        if bad:
            uncovered.append(sample)
            if len(notes) < 8:
                notes.append(f"取樣 {sample} 保留原外觀：{bad}。")
            result.append(originals[sample])
            continue
        if not apply or not bodies:
            result.append(originals[sample])
            continue
        removed, replacements, insertions = set(), {}, {}
        for key, values in bodies.items():
            body_index, body = values[0]
            original_avatar = avatars.get(key, ())
            candidate = [component for slot in AVATAR_SLOTS if slot in enabled_slots for component in by_slot[slot]]
            # A recorded body-only shadow remains a body-only shadow. A normal
            # opaque body can acquire clothes at its existing source anchor.
            if not original_avatar and body.rgba != (255, 255, 255, 255):
                candidate = [component for component in candidate if component.slot == "skin"]
            visible = []
            for component in candidate:
                if component.slot != "skin" and source_weight(replace(body, image_path=component.image_path, role="clothes")) is None:
                    bad = f"部件 {component.image_path} 沒有可核對的來源後綴排序"
                    break
                show, error = validate(component, body) if validate else (True, "")
                if error:
                    bad = error
                    break
                if show:
                    visible.append(component)
            if bad:
                break
            removed.add(body_index)
            removed.update(index for index, draw in original_avatar)
            anchors = [(index, source_weight(draw)) for index, draw in groups[key] if source_weight(draw) is not None]
            existing = {draw.image_path: (index, draw) for index, draw in original_avatar}
            for component in sorted(visible, key=lambda component: layer_weight(component.image_path, component.slot)):
                if component.slot == "skin":
                    replacement = body if body.image_path == component.image_path else replace(body, image_path=component.image_path)
                    replacements[body_index] = (RenderDraw(replacement, component.archive_id, "skin", (body.image_path,)),)
                    continue
                if component.image_path in existing:
                    index, original = existing[component.image_path]
                    replacements[index] = (RenderDraw(original, component.archive_id, component.slot, (original.image_path,)),)
                    continue
                weight = layer_weight(component.image_path, component.slot)[0]
                anchor = next((index for index, old_weight in anchors if old_weight >= weight), anchors[-1][0] + 1)
                replacement = replace(body, image_path=component.image_path, role="clothes")
                old_paths = tuple(draw.image_path for index, draw in original_avatar if avatar_slot(draw.image_path) == component.slot)
                insertions.setdefault(anchor, []).append((body_index, weight,
                    RenderDraw(replacement, component.archive_id, component.slot, old_paths)))
        if bad:
            uncovered.append(sample)
            if len(notes) < 8:
                notes.append(f"取樣 {sample} 保留原外觀：{bad}。")
            result.append(originals[sample])
            continue
        draws = []
        for index in range(len(frame.layers) + 1):
            draws.extend(value[2] for value in sorted(insertions.get(index, ()), key=lambda value: (value[0], value[1])))
            if index in replacements:
                draws.extend(replacements[index])
            elif index < len(frame.layers) and index not in removed:
                draws.append(RenderDraw(frame.layers[index]))
        result.append(tuple(draws))
        applied.append(sample)
    if uncovered:
        notes.append(f"{len(uncovered)} 個取樣保留原錄製外觀；未只替換其中一部分或挪用其他索引。")
    return OverlayPlan(tuple(result), eligible_found, tuple(applied), tuple(uncovered), tuple(notes))
