"""Pure source-name grouping for real avatar parts, without any game writes.

Grouping says only that filename suffix layers share one item code. It does not
claim a decoded game equipment database or complete client rendering rules.
"""
from __future__ import annotations

from collections import OrderedDict
from pathlib import PurePosixPath
import re

from .contracts import WardrobeItem, WardrobeSlot


SLOT_LABELS = {
    "skin": "身體／皮膚", "shoes": "鞋子", "pants": "下裝", "coat": "上裝",
    "belt": "腰部", "neck": "胸部", "face": "臉部", "hair": "頭髮", "cap": "帽子",
    "aura": "光環", "weapon": "武器外觀",
}
SLOT_ORDER = tuple(SLOT_LABELS)
DEFAULT_SLOTS = {"skin", "shoes", "pants", "coat", "hair"}

# Independently represented filename-layer facts from the community reference
# KoishiEx mplserial.txt / avatar::getWeight, commit f240ddb79942917103a41e37afb9b83c37e661b2.
# This old reference is a preview rule, not proof of today's client state order.
_LAYER_WEIGHTS = {
    "shoes_f": 2880, "belt_f": 2870, "pants_f": 2860, "coat_f": 2850,
    "neck_f": 2840, "face_f": 2830, "cap_f": 2810, "face_g": 2750,
    "face_a": 2700, "weapon_c": 2600, "cap_c": 2500, "hair_c": 2400,
    "neck_e": 2350, "coat_c": 2300, "neck_g": 2251, "neck_c": 2200,
    "weapon_a": 2150, "cap_g": 2125, "cap_a": 2100, "hair_a": 2000,
    "neck_x": 1975, "belt_g": 1951, "belt_c": 1950, "face_c": 1925,
    "neck_a": 1900, "coat_g": 1850, "coat_a": 1800, "belt_a": 1700,
    "shoes_c": 1600, "pants_g": 1501, "pants_a": 1500, "shoes_g": 1450,
    "shoes_a": 1400, "pants_b": 1300, "shoes_h": 1250, "shoes_b": 1200,
    "pants_h": 1151, "pants_d": 1150, "belt_b": 1100, "neck_b": 1000,
    "coat_h": 925, "coat_b": 900, "belt_d": 850, "hair_b": 800,
    "cap_h": 750, "cap_b": 700, "weapon_b": 650, "neck_d": 600,
    "neck_h": 550, "coat_d": 500, "hair_d": 400, "cap_d": 300,
    "weapon_d": 200, "face_b": 100,
}


def layer_weight(entry_name: str, slot: str = "") -> tuple[int, str]:
    if slot == "skin" or "/skin/" in entry_name.casefold():
        return 50, entry_name.casefold()
    match = re.search(r"(shoes|belt|pants|coat|neck|face|cap|hair|weapon)\d+([a-z])([0-9]?)(?:_.*)?\.img$", entry_name, re.I)
    if match:
        part, suffix, sub = match.groups()
        return _LAYER_WEIGHTS.get(part.casefold() + "_" + suffix.casefold(), 1750) + int(sub or 0), entry_name.casefold()
    # A source with no recognized suffix stays visible under an explicit
    # fallback preview order; it is not silently treated as a game rule.
    fallback = {"shoes": 1400, "pants": 1500, "coat": 1800, "hair": 2000}
    return fallback.get(slot, 1750), entry_name.casefold()


def item_groups(archive_id: str, source_path: str, slot: str, entries) -> WardrobeSlot:
    """Retain every IMG, grouping only its alphabetic suffix layers.

    For example pants0000d belongs to pants0000, while (tn)coat0000 and
    coat0000_mask1 are independent alternatives to coat0000. Unknown naming
    patterns are exposed as exact individual tables instead of being dropped.
    """
    groups: OrderedDict[str, list[str]] = OrderedDict()
    pattern = re.compile(r"^(.*?(?:" + re.escape(slot) + r"|body|skin))(\d+)([a-z]*[0-9]?)(.*)\.img$", re.I)
    for entry in entries:
        name = entry.name if hasattr(entry, "name") else str(entry)
        if not name.casefold().endswith(".img"):
            continue
        path = PurePosixPath(name)
        match = pattern.fullmatch(path.name)
        if match:
            prefix, number, suffix, extra = match.groups()
            stem = str(path.with_name(prefix + number + extra))
        else:
            stem = str(path.with_suffix(""))
        # Skin tables are poses in their own right. Keep their exact source IDs.
        if slot == "skin":
            stem = name
        groups.setdefault(stem, []).append(name)

    def source_order(name):
        match = pattern.fullmatch(PurePosixPath(name).name)
        return (match.group(3).casefold() if match else "", name.casefold())

    items = []
    default = None
    for stem, names in groups.items():
        names = tuple(sorted(names, key=source_order))
        item_id = archive_id + "::" + stem
        label = PurePosixPath(stem).name
        parsed = pattern.fullmatch(PurePosixPath(names[0]).name)
        source_code = parsed.group(2) if parsed else ""
        items.append(WardrobeItem(item_id, label, archive_id, names,
                     tuple(source_path + "::" + name for name in names), None,
                     f"{len(names)} 個來源圖層；依原始圖片索引對照。", source_code))
        if re.search(r"(?:" + re.escape(slot) + r"|body|skin)0{4}(?:\.img)?$", label, re.I) and not label.startswith("("):
            default = item_id
    items.sort(key=lambda item: (item.id != default,
        item.label.startswith("(") or "_mask" in item.label.casefold(),
        int(item.source_code) if item.source_code else 10**18, item.label.casefold()))
    return WardrobeSlot(slot, SLOT_LABELS.get(slot, slot), tuple(items), default)


def color_family_candidate(item: WardrobeItem):
    """A numeric candidate, never proof that neighbouring items are colours.

    Source layers a/b/c/d stay inside an item. Only item codes with an explicit
    last-two-digit colour value 00..03 may be compared by the source validator.
    Prefixes, masks, other suffix variants and containing archives stay separate.
    """
    if not item.source_code or len(item.source_code) < 4:
        return None
    color = int(item.source_code[-2:])
    if color > 3:
        return None
    name = PurePosixPath(item.entry_names[0]).name
    match = re.fullmatch(r"(.*?(?:body|skin|shoes|pants|coat|belt|neck|face|hair|cap))(\d+)([a-z]*[0-9]?)(.*)\.img", name, re.I)
    if not match or match.group(2) != item.source_code:
        return None
    prefix, code, _layer, extra = match.groups()
    directory = str(PurePosixPath(item.entry_names[0]).parent)
    return item.archive_id + "::" + directory + "/" + prefix + code[:-2] + "{00-03}" + extra, color


def normalize_outfit(wardrobe, outfit=None) -> dict[str, dict]:
    """Validate selections against this character's real indexed source items."""
    result = {slot: dict(value) for slot, value in wardrobe.default_outfit.items()}
    if outfit is None:
        return result
    if not isinstance(outfit, dict):
        raise ValueError("時裝搭配必須是部位與選項的對照。")
    slots = {slot.id: slot for slot in wardrobe.slots}
    for slot_id, choice in outfit.items():
        if slot_id not in slots:
            raise ValueError(f"目前角色沒有這個時裝部位：{slot_id}")
        if not isinstance(choice, dict):
            raise ValueError(f"時裝部位 {slot_id} 的選項不完整。")
        enabled = choice.get("enabled", result[slot_id]["enabled"])
        item_id = choice.get("item_id", result[slot_id]["item_id"])
        if not isinstance(enabled, bool):
            raise ValueError("時裝顯示選項必須是開啟或關閉。")
        if enabled and item_id is not None and item_id not in {item.id for item in slots[slot_id].items}:
            raise ValueError(f"時裝項目不屬於目前角色的 {slots[slot_id].label} 部位。")
        result[slot_id] = {"enabled": enabled, "item_id": item_id}
    return result
