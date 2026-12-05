"""Read-only resource catalog and bounded clip loading for the desktop viewer.

Image tables are deliberately not described as skill choreography. Source ANI
frame order/delays are used only when an actual script reference is available.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import nullcontext
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
import json
import hashlib
import math
from io import BytesIO
from pathlib import Path, PurePosixPath
import os
import re
import struct
from threading import RLock
from typing import Callable

from .contracts import (Action, CatalogSnapshot, Character, Choice, Clip, Frame, Job,
                        EffectReference, Layer, PoseTable, RenderTransform, SkillIconRef, SkillNode,
                        SkillTree, ThumbnailCell, ThumbnailPage, Wardrobe)
from .npk import ImageEntry, NpkArchive, NpkError
from .image_decode import ImgError, ImgImage
from .skill_cache import SkillClipCache

Progress = Callable[..., None] | None
_SKIN = re.compile(r"^sprite_character_([a-z]+)_(at)?equipment_avatar_skin\.npk$", re.I)
_FAMILIES = {
    "swordman": ("鬼劍士（男）", "鬼劍士（女）"),
    "fighter": ("格鬥家（女）", "格鬥家（男）"),
    "gunner": ("神槍手（男）", "神槍手（女）"),
    "mage": ("魔法師（女）", "魔法師（男）"),
    "priest": ("聖職者（男）", "聖職者（女）"),
    "thief": ("暗夜使者（女）", "暗夜使者（其他圖片資源）"),
    "knight": ("守護者（女）", "守護者（其他圖片資源）"),
    "demoniclancer": ("魔槍士（男）", "魔槍士（其他圖片資源）"),
    "gunblader": ("槍劍士（男）", "槍劍士（其他圖片資源）"),
    "archer": ("弓箭手（女）", "弓箭手（其他圖片資源）"),
}
# Explicit base identities paired with the already identified body archives.
# Creator and Dark Knight deliberately have no inferred shared-body alias.
_PUBLIC_BODY_GROUPS = {
    "Male Slayer": "swordman", "Female Slayer": "atswordman",
    "Female Fighter": "fighter", "Male Fighter": "atfighter",
    "Male Gunner": "gunner", "Female Gunner": "atgunner",
    "Female Mage": "mage", "Male Mage": "atmage",
    "Male Priest": "priest", "Female Priest": "atpriest",
    "Thief": "thief", "Knight": "knight", "Demonic Lancer": "demoniclancer",
    "Agent": "gunblader", "Archer": "archer",
}
_PREVIEW_NOTE = "這是圖片表瀏覽：圖片索引順序不是已核實的技能動作順序，原始動作時長未知；100 ms 僅作預覽節奏。"
_ANCHOR_NOTE = "以首張圖片的原始畫布中心作共用預覽原點，所有幀保留相對位移；此原點並非已核實的遊戲腳底座標。"
_OUTFIT_NOTE = "服裝使用所選同角色部件及相同圖片索引；多個後綴圖層依社群 KoishiEx 舊版拼合順序預覽，未解析當前遊戲裝備資料或完整混合規則。"
_ICON_ATLAS_NOTES = ("原生圖示索引庫，尚未對應技能；IMG 索引不是技能清單位置。",
                     "僅檢視來源原始畫布；不推導技能身分、原生 K 面板位置或動畫編排。")


class ReaderError(ValueError):
    """An expected resource or source-format problem, explained in Chinese."""


def _progress(callback: Progress, message: str) -> None:
    # Do not catch callback exceptions: the UI uses this as its cancellation point.
    if callback:
        callback(message)


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower().strip("[]"))


def _kind(path: str) -> str:
    path = path.replace("\\", "/").lower()
    if "equipment/avatar/" in path and "/skin/" not in path:
        return "clothes"
    if any(piece in path for piece in ("/effect/", "/ateffect/", "/passiveobject/", "/cutscene/")):
        return "effects"
    return "body"


@dataclass(frozen=True)
class _Group:
    id: str
    family: str
    at: bool
    label: str
    skin_archive: str


@dataclass(frozen=True)
class _Route:
    id: str
    character: str
    label: str
    kind: str
    archive: str = ""
    animation_paths: tuple[str, ...] = ()
    source_paths: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    public_skill: object | None = None
    public_owner: str = ""
    replay_reference: object | None = None
    script_skill: object | None = None
    reference_only: bool = False


@dataclass
class _State:
    root: Path
    files: dict[str, Path]
    groups: dict[str, _Group]
    routes: dict[str, _Route]
    character_groups: dict[str, _Group] = field(default_factory=dict)
    catalog: object | None = None
    public_catalog: object | None = None
    notes: tuple[str, ...] = ()
    wardrobes: dict[str, Wardrobe] = field(default_factory=dict)
    pose_tables: dict[str, tuple[PoseTable, ...]] = field(default_factory=dict)
    body_group_evidence: dict[str, tuple[str, ...]] = field(default_factory=dict)
    inspected_body_groups: set[str] = field(default_factory=set)
    wardrobe_rows: dict[tuple[str, str], tuple] = field(default_factory=dict)
    actions_by_job: dict[str, tuple[Action, ...]] = field(default_factory=dict)
    job_characters: dict[str, str] = field(default_factory=dict)
    replay_probes: dict[tuple, dict] = field(default_factory=dict)
    characters: dict[str, Character] = field(default_factory=dict)
    character_sources: dict[str, object] = field(default_factory=dict)
    character_kinds: dict[str, str] = field(default_factory=dict)
    character_locks: dict[str, object] = field(default_factory=dict)
    entry_digests: dict[tuple[str, str], str] = field(default_factory=dict)
    shared_basic_actions: dict[str, tuple[Action, ...]] = field(default_factory=dict)
    local_asset_index: object | None = None
    local_icon_refs: dict[str, object] = field(default_factory=dict)
    local_icon_tables: dict[str, tuple[PoseTable, ...]] = field(default_factory=dict)
    job_outfit_references: dict[str, tuple] = field(default_factory=dict)
    job_outfit_source_stamps: dict[str, tuple] = field(default_factory=dict)
    job_outfit_catalog_stamp: tuple | None = None


@dataclass(frozen=True)
class _LayerSpec:
    image: ImgImage
    index: int
    x: int
    y: int
    name: str
    kind: str
    source: str


class _LazyRasterPixels:
    """Decode a disk raster only if an existing pixel guard needs its RGBA."""
    def __init__(self, service, source):
        self.service, self.source = service, source

    def convert(self, mode):
        return self.service._raster_pixels(self.source).convert(mode)


class ReaderService:
    """Folder-name scan, explicit script catalog, and lazy NPK image loading.

    Ordinary clips retain at most 96 MiB of referenced RGBA crops/atlas pixels.
    Larger replays retain shared lossless PNG sources under a separate 192 MiB
    budget, with a 64 MiB single-image/atlas decode limit. The viewer decodes only
    the current frame. Oversized inputs are explained; no sequence is truncated.
    """

    def __init__(self, *, max_clip_bytes: int = 96 * 1024 * 1024,
                 max_archive_cache: int = 8, preview_frame_ms: int = 100,
                 max_replay_encoded_bytes: int = 192 * 1024 * 1024,
                 max_thumbnail_cache_bytes: int = 16 * 1024 * 1024,
                 runtime_dir=None, resource_budget=None, skill_cache=None):
        self.max_clip_bytes = max(1, int(max_clip_bytes))
        self.max_archive_cache = max(1, int(max_archive_cache))
        self.preview_frame_ms = max(1, int(preview_frame_ms))
        self.max_replay_encoded_bytes = max(1, int(max_replay_encoded_bytes))
        self._scripts_root: Path | None = None
        self._state: _State | None = None
        self._archives: OrderedDict[str, NpkArchive] = OrderedDict()
        self._archive_signatures = {}
        self._lock = RLock()
        self.max_thumbnail_cache_bytes = max(1, int(max_thumbnail_cache_bytes))
        self._thumbnail_cache = OrderedDict()
        self._thumbnail_bytes = 0
        self._skill_cache = skill_cache if skill_cache is not None else SkillClipCache()
        self._skill_cache_dependencies = OrderedDict()
        self._source_generation = 0
        self._budget_reclaimer_token = None
        self._resource_budget = resource_budget
        self._owns_resource_budget = resource_budget is None and runtime_dir is not None
        if self._owns_resource_budget:
            from .resource_budget import ResourceBudget
            self._resource_budget = ResourceBudget(runtime_dir)
        if self._resource_budget is not None:
            self._budget_reclaimer_token = self._resource_budget.add_memory_reclaimer(self._reclaim_skill_cache)
            self._skill_cache.set_max_bytes(self._resource_budget.read_policy()["budget_bytes"])

    def set_scripts_root(self, path: str | Path | None) -> None:
        """Choose a separate extracted-script folder; never writes to the game."""
        if path is None or not str(path).strip():
            selected = None
        else:
            selected = Path(path)
            if not selected.is_dir():
                raise ReaderError("解出的腳本資料夾不存在，請選擇包含角色與動畫腳本的資料夾。")
        with self._lock:
            self._scripts_root = selected

    def _clear_caches(self) -> None:
        with self._lock:
            for archive in self._archives.values():
                archive.close()
            self._archives.clear()
            self._archive_signatures.clear()
            self._thumbnail_cache.clear()
            self._thumbnail_bytes = 0
            self._skill_cache.clear()
            self._skill_cache_dependencies.clear()
            self._source_generation += 1

    def close(self) -> None:
        if self._budget_reclaimer_token is not None:
            self._resource_budget.remove_memory_reclaimer(self._budget_reclaimer_token)
            self._budget_reclaimer_token = None
        self._clear_caches()
        if self._owns_resource_budget:
            self._resource_budget.close()

    def runtime_budget_status(self):
        """Shared measured memory/policy, distinct from an OS hard limit."""
        if self._resource_budget is None:
            self._skill_cache.expire()
            return {"available": False, "error": "此服務未啟用跨視窗資源管理。", "skill_cache": self._skill_cache.status()}
        self.maintain_skill_cache()
        status = self._resource_budget.status()
        if status.get("over_budget"):
            with self._lock:
                self._thumbnail_cache.clear()
                self._thumbnail_bytes = 0
            status = self._resource_budget.status()
        return {**status, "skill_cache": self._skill_cache.status()}

    def _reclaim_skill_cache(self):
        return self._skill_cache.evict_one()

    def maintain_skill_cache(self):
        """Timer-safe idle expiry, with inactive LRU release under shared pressure."""
        self._skill_cache.expire()
        if self._resource_budget is not None:
            status = self._resource_budget.status()
            while status.get("over_budget"):
                if not self._skill_cache.evict_one():
                    break
                status = self._resource_budget.status()
            self._skill_cache.set_max_bytes(status["budget_bytes"])
        return self._skill_cache.status()

    def set_active_skill_clips(self, clips):
        """Pin shown/base/local clip identities without retaining UI objects.

        Local/overlay rasters also keep their own ordinary references and disk
        pins. Cache eviction never force-closes those shared image objects.
        """
        keys, seen, pending = set(), set(), list(clips)
        while pending:
            clip = pending.pop()
            if clip is None or id(clip) in seen:
                continue
            seen.add(id(clip))
            key = getattr(clip, "_skill_cache_key", None)
            if key is not None:
                keys.add(key)
            keys.update(getattr(clip, "_skill_source_cache_keys", ()))
            pending.append(getattr(clip, "_recording_origin", None))
        self._skill_cache.set_active_keys(keys)

    @staticmethod
    def _is_skill_route(route):
        return route is not None and (route.kind in ("public_skill", "client_recording") or route.script_skill is not None)

    @staticmethod
    def _file_signature(path):
        path = Path(path)
        normalized = os.path.normcase(os.path.abspath(path))
        try:
            stat = path.stat()
            return normalized, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
        except OSError:
            return normalized, None

    def _skill_dependency_paths(self, state, route, clip=None):
        sources = list(route.source_paths) + list(route.animation_paths)
        if route.archive in state.files:
            sources.append(str(state.files[route.archive]))
        if route.replay_reference is not None:
            sources.append(route.replay_reference.path)
        if route.public_skill is not None and state.public_catalog is not None:
            sources.extend(item.path for item in state.public_catalog.replay_candidates(route.public_skill, route.public_owner))
        if clip is not None:
            sources.extend(clip.source_paths)
            sources.extend(layer.source for frame in clip.frames for layer in frame.layers)
        paths = set()
        for raw in sources:
            raw = str(raw)
            if not raw or "://" in raw:
                continue
            raw = raw.split("::", 1)[0].split("#IMG", 1)[0]
            path = Path(raw)
            if not path.is_absolute():
                if state.catalog is not None:
                    path = Path(self._script_source_path(state.catalog.source, raw).split("::", 1)[0])
                else:
                    path = state.root / raw
            paths.add(os.path.normcase(os.path.abspath(path)))
        return paths

    def _skill_cache_identity(self, state, character_id, job_id, action_id, variant_id="", outfit=None, clip=None):
        selected = None
        chosen = str(variant_id or action_id)
        route = state.routes.get(chosen)
        if route is None and "::" in chosen:
            root_id, selected = chosen.split("::", 1)
            route = state.routes.get(root_id)
        if not self._is_skill_route(route) or route.character != character_id:
            return None
        normalized_outfit = self._outfit_choices(character_id, outfit) if outfit is not None else None
        outfit_key = json.dumps(normalized_outfit, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if normalized_outfit is not None else ""
        family = (self._source_generation, character_id, route.id, selected or "", outfit_key)
        paths = self._skill_dependency_paths(state, route, clip)
        with self._lock:
            paths.update(self._skill_cache_dependencies.get(family, ()))
            if clip is not None:
                self._skill_cache_dependencies[family] = tuple(sorted(paths))
                self._skill_cache_dependencies.move_to_end(family)
                while len(self._skill_cache_dependencies) > 4096:
                    self._skill_cache_dependencies.popitem(last=False)
        stamp = tuple(self._file_signature(path) for path in sorted(paths))
        fingerprint = hashlib.sha256(repr(stamp).encode("utf-8")).hexdigest()
        return ("skill-v065", self._source_generation, self._source_key(state.root), character_id,
                job_id, route.id, selected or "", outfit_key, fingerprint)

    def skill_clip_cache_key(self, character_id, job_id, action_id, variant_id="", *, outfit=None):
        """Opaque source/version/variant/outfit identity for lightweight UI state."""
        with self._lock:
            state = self._state
        if state is None:
            return None
        return self._skill_cache_identity(state, character_id, job_id, action_id, variant_id, outfit)

    def _skill_cache_key_is_current(self, key):
        """Check retained source identity independently of cache residency."""
        if not isinstance(key, tuple) or len(key) != 9 or key[0] != "skill-v065":
            return False
        action_id = key[5] + ("::" + key[6] if key[6] else "")
        outfit = json.loads(key[7]) if key[7] else None
        return self.skill_clip_cache_key(key[3], key[4], action_id, outfit=outfit) == key

    def get_cached_skill_clip(self, key):
        # Recompute the source guard even when a UI retained an older key.
        if not self._skill_cache_key_is_current(key):
            return None
        return self._skill_cache.get(key)

    def configure_runtime_budget(self, total_bytes=None, *, allow_multiple_instances=None,
                                 disk_cache_enabled=None, disk_budget_bytes=None):
        """Forward only explicitly changed shared settings, atomically."""
        if self._resource_budget is None:
            raise ReaderError("此服務未啟用跨視窗資源管理，無法修改共享設定。")
        result = self._resource_budget.configure(total_bytes, allow_multiple_instances=allow_multiple_instances,
            disk_cache_enabled=disk_cache_enabled, disk_budget_bytes=disk_budget_bytes)
        self.maintain_skill_cache()
        return result

    @staticmethod
    def _single_decode_peak(image, index):
        info = image.frame_info(index)
        atlas = max((sprite.width * sprite.height * 4 for sprite in image.sprites), default=0)
        # Inflate buffers, cached source pixels, returned crop and PNG workspace
        # can coexist. Reserve before reading/decoding, not after retaining it.
        return max(256 * 1024, 6 * (info.width * info.height * 4 + atlas))

    def _retained_decode_peak(self, sources):
        unique = {(id(image), index): (image, index) for image, index in sources}
        raw, per_image, images = 0, {}, {}
        for image, index in unique.values():
            info = image.frame_info(index)
            size = info.width * info.height * 4
            raw += size
            per_image[id(image)] = per_image.get(id(image), 0) + size
            images[id(image)] = image
        cached = sum(min(getattr(image, "_cache_limit", 32 * 1024 * 1024), per_image[key] +
            sum(sprite.width * sprite.height * 4 for sprite in image.sprites)) for key, image in images.items())
        scratch = max((self._single_decode_peak(image, index) for image, index in unique.values()), default=0)
        return raw + cached + scratch

    def _read_source_frame(self, image, index):
        if self._resource_budget is None:
            return image.get_frame(index)
        reservation = self._resource_budget.try_reserve(self._single_decode_peak(image, index), purpose="source image decode")
        if reservation is None:
            raise ReaderError("所有視窗的記憶體用量已接近共享目標，這次未再解碼新貼圖；目前畫面與來源參照保留。可提高目標或關閉其他預覽後重試。")
        with reservation:
            return image.get_frame(index)

    def _read_replay(self, path, progress=None):
        from .skill_replay import load_replay
        if self._resource_budget is None:
            return load_replay(path)
        from .replay_allocation import replay_allocation_estimate
        preflight = self._resource_budget.try_reserve(4 * 1024 * 1024, purpose="recording allocation preflight")
        if preflight is None:
            raise ReaderError("共享記憶體目標暫無錄製檢查空間；目前畫面保留，尚未讀入新錄製。")
        with preflight:
            estimate = replay_allocation_estimate(path, progress)
        reservation = self._resource_budget.try_reserve(estimate["estimated_peak_bytes"], purpose="recording parser workspace")
        if reservation is None:
            raise ReaderError("這份錄製的完整取樣需要更多共享記憶體空間；目前畫面保留，未執行新錄製解析。可關閉其他預覽或提高共享目標後重試。")
        with reservation:
            return load_replay(path)

    def _replay_assembly_reservation(self, replay):
        if self._resource_budget is None:
            return nullcontext()
        peak = len(replay.frames) * 2048 + sum(4096 + len(layer.image_path) * 8 + len(layer.shader) * 4 +
            len(getattr(layer, "source_payload", b"")) * 4 + len(layer.state_pushes) * 64
            for frame in replay.frames for layer in frame.layers)
        reservation = self._resource_budget.try_reserve(max(1, peak), purpose="recording render structures")
        if reservation is None:
            raise ReaderError("共享記憶體目標暫無完整錄製圖層與來源記錄的空間；目前畫面保留，沒有截短取樣。")
        return reservation

    def _disk_pixels(self, pixels):
        """Temporary private runtime cache; never an asset export or project."""
        from .resource_budget import BudgetExceeded
        buffer = BytesIO()
        pixels.save(buffer, format="PNG", compress_level=1)
        try:
            return self._resource_budget.put_png(buffer.getvalue(), image_size=pixels.size,
                alpha_bounds=pixels.getchannel("A").getbbox())
        except (BudgetExceeded, OSError, ValueError) as exc:
            raise ReaderError("暫存貼圖快取無法容納完整來源，這次載入已停止；目前畫面保留。" + str(exc)) from exc

    def _raster_pixels(self, source):
        on_disk = hasattr(source, "read_bytes")
        encoded_bytes = isinstance(source, (bytes, bytearray, memoryview))
        if not on_disk and not encoded_bytes:
            return source
        from PIL import Image
        size = source.image_size if on_disk else struct.unpack(">II", source[16:24])
        length = source.byte_length if on_disk else len(source)
        reservation = self._resource_budget.try_reserve(max(256 * 1024, size[0] * size[1] * 16 + length * 2), purpose="cached image preview") if self._resource_budget is not None else nullcontext()
        if reservation is None:
            raise ReaderError("共享記憶體目標暫無空間解碼此快取圖片；目前畫面保留。")
        with reservation:
            with Image.open(BytesIO(source.read_bytes() if on_disk else source)) as encoded:
                return encoded.convert("RGBA")

    def _prepare_replay_pixels(self, sources, encoded_mode, progress):
        """Admit the full crop set, or spill each crop before retaining more."""
        raw, packed, sizes, byte_count = {}, {}, {}, 0
        managed = self._resource_budget is not None
        if not managed and not encoded_mode:
            return raw, packed, sizes, byte_count, False, False, ""
        if encoded_mode:
            raw_size = sum(image.frame_info(index).width * image.frame_info(index).height * 4 for image, index in sources.values())
            peak = min(self.max_replay_encoded_bytes + 64 * 1024 * 1024, raw_size + 1024 * len(sources))
            peak += max((self._single_decode_peak(image, index) for image, index in sources.values()), default=0)
        else:
            peak = self._retained_decode_peak(sources.values())
        reservation = self._resource_budget.try_reserve(peak, purpose="complete replay pixels") if managed and peak else nullcontext()
        disk_mode = reservation is None
        if disk_mode and not self._resource_budget.read_policy().get("disk_cache_enabled", False):
            raise ReaderError("所有視窗的貼圖記憶體已接近共享目標，磁碟快取未啟用；目前錄製畫面保留，這次未載入新錄製。")
        encoded_mode |= disk_mode
        try:
            with reservation if reservation is not None else nullcontext():
                for number, (key, (image, index)) in enumerate(sources.items()):
                    if number % 8 == 0:
                        _progress(progress, f"準備{'暫存' if disk_mode else '共用'}貼圖 {number + 1}/{len(sources)}…")
                    single = self._resource_budget.try_reserve(self._single_decode_peak(image, index), purpose="replay disk staging") if disk_mode else nullcontext()
                    if single is None:
                        raise ReaderError("共享記憶體目標暫無單張錄製貼圖的解碼空間；目前畫面保留，未截短錄製。")
                    try:
                        with single:
                            decoded = image.get_frame(index)
                            if not encoded_mode:
                                raw[key] = decoded
                                continue
                            size = decoded.image.size
                            if disk_mode:
                                payload = self._disk_pixels(decoded.image)
                                byte_count += payload.byte_length
                            else:
                                buffer = BytesIO()
                                decoded.image.save(buffer, format="PNG", compress_level=1)
                                payload = buffer.getvalue()
                                byte_count += len(payload)
                                if byte_count > self.max_replay_encoded_bytes:
                                    return {}, {}, {}, byte_count, True, False, (f"共用無損貼圖超過 {self.max_replay_encoded_bytes / 1024 / 1024:g} MiB 壓縮資料預算；未載入任何截短錄製，請改選較小來源。")
                                del buffer
                            packed[key], sizes[key] = payload, size
                            del decoded, payload
                    except ReaderError:
                        raise
                    except (OSError, ImgError, IndexError, ValueError):
                        packed[key] = None
                    finally:
                        if encoded_mode:
                            image.clear_cache()
        finally:
            for image, _ in sources.values():
                image.clear_cache()
        return raw, packed, sizes, byte_count, encoded_mode, disk_mode, ""

    def _ready_state(self, character_id: str = "") -> _State:
        with self._lock:
            state = self._state
        if state is None:
            raise ReaderError("請先選擇遊戲資料夾並掃描資源。")
        if character_id and character_id not in state.characters and character_id not in state.character_groups and not any(
                route.character == character_id for route in state.routes.values()):
            raise ReaderError("目前來源中找不到這個角色，請重新掃描。")
        return state

    def _character_group(self, state: _State, character_id: str) -> _Group | None:
        """Use explicit replay body draws for identities without a body alias."""
        group = state.character_groups.get(character_id)
        if group or character_id in state.inspected_body_groups:
            return group
        state.inspected_body_groups.add(character_id)
        from .public_catalog import REPLAY_OWNERS, replay_recordings
        from .skill_replay import ReplayFormatError, load_replay
        owner = character_id.removeprefix("public:")
        folder = REPLAY_OWNERS.get(owner)
        if not folder:
            return None
        for reference in replay_recordings(state.root, folder)[:16]:
            try:
                replay = self._read_replay(reference.path)
            except (OSError, ReplayFormatError):
                continue
            paths = {layer.image_path.casefold().replace("\\", "/") for frame in replay.frames
                     for layer in frame.layers if layer.role == "body" and "/avatar/skin/" in layer.image_path.casefold().replace("\\", "/")}
            found = set()
            for source in paths:
                prefix = source.rsplit("/", 1)[0].replace("/", "_") + ".npk"
                for group_id, possible in state.groups.items():
                    if possible.skin_archive == prefix:
                        archive = self._archive(state, prefix)
                        try:
                            archive.entry(source)
                        except KeyError:
                            continue
                        found.add(group_id)
            if len(found) == 1:
                group = state.groups[next(iter(found))]
                state.character_groups[character_id] = group
                state.body_group_evidence[character_id] = (reference.path,
                    "身體圖片組取自此角色錄製中實際 body draw 的 IMG 引用；不是以角色名稱猜測共用身體。",
                    *sorted(paths))
                return group
        return None

    def wardrobe(self, character_id: str, progress: Progress = None) -> Wardrobe:
        """Index every real avatar slot/item without reading pixel payloads."""
        from .wardrobe import DEFAULT_SLOTS, SLOT_ORDER, item_groups
        from .contracts import WardrobeSlot
        state = self._ready_state(character_id)
        with self._lock:
            cached = state.wardrobes.get(character_id)
        if cached is not None:
            return cached
        source_key = hashlib.sha256(os.path.normcase(os.path.abspath(state.root)).encode("utf-8")).hexdigest()
        group = self._character_group(state, character_id)
        if group is None:
            return Wardrobe(character_id, notes=("這個角色尚未建立有來源依據的身體與時裝圖片組對應。",), source_key=source_key)
        prefix = group.skin_archive[:-len("skin.npk")]
        names = [name for name in state.files if name.startswith(prefix) and name.endswith(".npk")]
        names.sort(key=lambda name: (SLOT_ORDER.index(name[len(prefix):-4])
                    if name[len(prefix):-4] in SLOT_ORDER else len(SLOT_ORDER), name))
        collected, notes = {}, list(state.body_group_evidence.get(character_id, ()))
        for name in names:
            package_slot = name[len(prefix):-4]
            _progress(progress, f"整理時裝部位：{package_slot}")
            try:
                archive = self._archive(state, name)
                entry_slots = {}
                for entry in archive.entries:
                    if not entry.name.casefold().endswith(".img"):
                        continue
                    match = re.search(r"/avatar/([^/]+)/", entry.name, re.I)
                    # The internal IMG path is authoritative. A coat NPK can
                    # contain body replacements and must not relabel them coat.
                    actual_slot = match.group(1).casefold() if match else package_slot
                    entry_slots.setdefault(actual_slot, []).append(entry)
                for slot_id, entries in entry_slots.items():
                    slot = item_groups(name, str(archive.path), slot_id, entries)
                    previous = collected.get(slot_id)
                    primary = name == prefix + slot_id + ".npk"
                    default = slot.default_item_id if primary else (previous.default_item_id if previous else slot.default_item_id)
                    if previous:
                        default = default or previous.default_item_id
                        slot = WardrobeSlot(slot_id, slot.label, previous.items + slot.items, default)
                    collected[slot_id] = slot
            except (ReaderError, NpkError, OSError) as exc:
                notes.append(f"{package_slot} 圖片包索引讀取失敗，未以其他部位取代。")
        slots = sorted(collected.values(), key=lambda slot: (SLOT_ORDER.index(slot.id)
                       if slot.id in SLOT_ORDER else len(SLOT_ORDER), slot.id))
        defaults = {slot.id: {"enabled": slot.id in DEFAULT_SLOTS and bool(slot.default_item_id),
                               "item_id": None if slot.id == "skin" else slot.default_item_id}
                    for slot in slots}
        if "skin" in defaults:
            defaults["skin"]["enabled"] = True
        notes.extend((_OUTFIT_NOTE, "遮罩及 (tn) 前綴保留為獨立來源選項，不會自動混入普通時裝；圖片數和缺索引在選取後核對。"))
        notes.append("預設搭配是此角色的基礎來源預覽部件；目前未核實各轉職的官方預設衣裝對照，也不把錄製中的穿搭當成官方預設。")
        result = Wardrobe(character_id, tuple(slots), defaults, tuple(notes), source_key)
        with self._lock:
            state.wardrobes[character_id] = result
        return result

    def _job_outfit_stamp(self, state, wardrobe, job_id, references):
        paths = {path for row in references for path in row.source_paths if path and "://" not in path}
        chosen = {choice["item_id"] for row in references if row.outfit
                  for choice in row.outfit.values() if choice.get("item_id")}
        paths.update(str(state.files[item.archive_id]) for slot in wardrobe.slots for item in slot.items
                     if item.id in chosen and item.archive_id in state.files)
        public = state.public_catalog
        if public is not None:
            from .public_catalog import REPLAY_OWNERS
            owner = wardrobe.character_id.removeprefix("public:")
            folder = REPLAY_OWNERS.get(owner)
            if public.replay_root is not None and folder:
                paths.add(str(public.replay_root / folder))
            character = next((row for row in public.characters() if row.id == wardrobe.character_id), None)
            job = next((row for row in public.jobs(character) if row.id == job_id), None) if character else None
            if job is not None:
                candidates = {}
                for skill in public.skills(character, job):
                    for reference in public.replay_candidates(skill, character):
                        if reference.match_kind in ("same-owner-exact-filename", "reviewed-explicit-fx-reference") and "_vp" not in Path(reference.path).stem.casefold():
                            candidates.setdefault(str(reference.path), (skill.name.casefold(), reference.relative_path.casefold()))
                paths.update(sorted(candidates, key=lambda path: candidates[path])[:4])
        return tuple(self._file_signature(str(path).split("::", 1)[0]) for path in sorted(paths))

    def job_outfit_options(self, character_id, job_id="", progress=None):
        """Lazy, source-referenced job appearances; unknown official rows stay explicit."""
        from .job_outfits import discover_job_outfits, options_for_character
        self.ensure_character(character_id, progress)
        state = self._ready_state(character_id)
        wardrobe = self.wardrobe(character_id, progress)
        jobs = state.characters[character_id].jobs
        selected = next((job for job in jobs if job.id == job_id), None)
        if job_id and selected is None:
            raise ReaderError("這個職業不屬於目前選擇的角色。")
        effective_id = (selected.parent_job_id or job_id) if selected is not None else job_id
        public = state.public_catalog
        catalog_stamp = tuple(self._file_signature(path) for path in
                              (public.skill_path, public.class_path, public.database)) if public is not None else ()
        with self._lock:
            if state.job_outfit_catalog_stamp is None:
                state.job_outfit_catalog_stamp = catalog_stamp
            elif catalog_stamp != state.job_outfit_catalog_stamp:
                raise ReaderError("職業外觀所用的來源目錄已改變，請重新讀取資料夾後再選擇；沒有沿用過期的職業對照。")
            lock = state.character_locks.setdefault("job-outfit:" + character_id + ":" + effective_id, RLock())
        if effective_id:
            with lock:
                previous = state.job_outfit_references.get(effective_id)
                stamp = self._job_outfit_stamp(state, wardrobe, effective_id, previous or ())
                if previous is None or state.job_outfit_source_stamps.get(effective_id) != stamp:
                    if previous is not None:
                        with self._lock:
                            state.wardrobes.pop(character_id, None)
                            state.wardrobe_rows = {key: rows for key, rows in state.wardrobe_rows.items() if key[0] != character_id}
                        wardrobe = self.wardrobe(character_id, progress)
                    discovered = discover_job_outfits(wardrobe, jobs, effective_id, state.public_catalog,
                        replay_loader=self._read_replay, progress=progress)
                    with self._lock:
                        if self._state is not state:
                            raise ReaderError("資料來源已切換，已停止先前職業外觀的讀取。")
                        state.job_outfit_references[effective_id] = tuple(discovered)
                        state.job_outfit_source_stamps[effective_id] = self._job_outfit_stamp(state, wardrobe, effective_id, discovered)
        references = tuple(option for key, rows in state.job_outfit_references.items()
                           if state.job_outfit_source_stamps.get(key) == self._job_outfit_stamp(state, wardrobe, key, rows)
                           for option in rows if option.character_id == character_id)
        return options_for_character(wardrobe, jobs, references=references)

    def job_default_outfit(self, character_id, job_id, progress=None):
        from .job_outfits import default_for_job
        references = self.job_outfit_options(character_id, job_id, progress)
        state = self._ready_state(character_id)
        return default_for_job(self.wardrobe(character_id, progress), state.characters[character_id].jobs,
                               job_id, references=references)

    @staticmethod
    def _offcanvas_avatar_placeholder(image, info):
        return (image.version == 4 and info.width == info.height == 1
                and info.x == info.canvas_width and info.y == 0
                and info.compression == 6 and info.stored_size == 4)

    def _item_shape_signature(self, state, item, progress):
        """Compare actual alpha shapes at bounded representative source poses."""
        images, signature = {}, []
        try:
            for name in item.entry_names:
                image = self._open_image(state, item.archive_id, name, images)
                rows = []
                for index in sorted({0, min(4, image.frame_count - 1), min(12, image.frame_count - 1)}):
                    if index < 0:
                        return None
                    info = image.frame_info(index)
                    if info.width * info.height > 4 * 1024 * 1024:
                        return None
                    shape = (info.width, info.height, info.x, info.y, info.canvas_width, info.canvas_height)
                    if self._offcanvas_avatar_placeholder(image, info):
                        alpha = "offcanvas-placeholder"
                    else:
                        pixels = self._read_source_frame(image, index).image
                        alpha = hashlib.sha256(pixels.getchannel("A").tobytes()).hexdigest()
                    rows.append((index, shape, alpha))
                component = PurePosixPath(name).name.replace(item.source_code, "{code}", 1)
                signature.append((component, image.frame_count, tuple(rows)))
            return tuple(signature)
        except (ReaderError, ImgError, NpkError, IndexError, OSError):
            return None
        finally:
            for image in images.values():
                image.clear_cache()

    def _wardrobe_color_rows(self, character_id, slot_id, progress=None):
        from .wardrobe import color_family_candidate
        state = self._ready_state(character_id)
        key = character_id, slot_id
        if key in state.wardrobe_rows:
            return state.wardrobe_rows[key]
        wardrobe = self.wardrobe(character_id, progress)
        slot = next((slot for slot in wardrobe.slots if slot.id == slot_id), None)
        if slot is None:
            raise ReaderError("目前角色沒有這個時裝部位。")
        candidates, sequence = {}, []
        for item in slot.items:
            candidate = color_family_candidate(item)
            group_id = candidate[0] if candidate else item.id
            if group_id not in candidates:
                sequence.append(group_id)
            candidates.setdefault(group_id, []).append((item, candidate[1] if candidate else None))
        rows = []
        for number, group_id in enumerate(sequence):
            members = candidates[group_id]
            colors = [color for item, color in members]
            if 2 <= len(members) <= 4 and None not in colors and len(set(colors)) == len(colors):
                cells = [None] * 4
                for item, color in members:
                    cells[color] = replace(item, style_id=group_id, color_id=color, grouping_evidence="pending")
                rows.append(tuple(cells))
            else:
                for item, color in members:
                    # Every exception remains reachable in its own row. Layers
                    # a/b/c/d are never mistaken for four selectable colours.
                    note = "單獨來源項目；沒有足夠證據把它與其他款式合為同款配色。"
                    item = replace(item, style_id=item.id, color_id=None, grouping_evidence=note)
                    cells = [None] * 4
                    cells[color if len(members) == 1 and color is not None else 0] = item
                    rows.append(tuple(cells))
        result = tuple(rows)
        if sum(item is not None for row in result for item in row) != len(slot.items):
            raise ReaderError("時裝分組索引不完整，未使用會遺失款式的分頁。")
        with self._lock:
            return state.wardrobe_rows.setdefault(key, result)

    def _prepare_wardrobe_page(self, character_id, slot_id, page, progress=None, *, page_size=16):
        """Validate only this page, committing evidence as one cancellable unit.

        Unvisited numeric candidates are a light index. A candidate is never
        returned as a colour row until its actual source shapes are checked.
        Rejected rows split in place; stable item IDs preserve reachability.
        """
        state = self._ready_state(character_id)
        original_rows = self._wardrobe_color_rows(character_id, slot_id, progress)
        rows = list(original_rows)
        replacements = {}
        rows_per_page = page_size // 4
        number = page * rows_per_page
        while number < min(len(rows), (page + 1) * rows_per_page):
            row = rows[number]
            members = [item for item in row if item is not None]
            if not any(item.grouping_evidence == "pending" for item in members):
                number += 1
                continue
            _progress(progress, f"核對本頁同款配色：{members[0].label}")
            signatures = [self._item_shape_signature(state, item, progress) for item in members]
            verified = signatures[0] is not None and all(value == signatures[0] for value in signatures[1:])
            if verified:
                note = "來源款號末兩位 00–03；相同部件集合、圖片數及代表索引 0/4/12 的座標與 alpha 形狀吻合（有界核對）。"
                checked = tuple(replace(item, grouping_evidence=note) if item else None for item in row)
                rows[number] = checked
                replacements.update((item.id, item) for item in checked if item)
            else:
                split = []
                for item in members:
                    item = replace(item, style_id=item.id, color_id=None,
                        grouping_evidence="此款與相鄰款的代表來源形狀未吻合，保留為獨立款。")
                    split.append((item, None, None, None))
                    replacements[item.id] = item
                rows[number:number + 1] = split
            number += 1
        # All above work is local. A cancellation leaves the previous layout and
        # evidence untouched; no half-verified colour group enters the cache.
        result = tuple(rows)
        if replacements:
            _progress(progress, "本頁配色核對完成，準備顯示…")
        with self._lock:
            # A newer worker may have checked another page while these sources
            # were read. Never replace its evidence with an older row snapshot.
            if state.wardrobe_rows.get((character_id, slot_id)) is original_rows:
                if replacements:
                    wardrobe = state.wardrobes[character_id]
                    slots = []
                    for slot in wardrobe.slots:
                        slots.append(replace(slot, items=tuple(replacements.get(item.id, item) for item in slot.items)) if slot.id == slot_id else slot)
                    state.wardrobes[character_id] = replace(wardrobe, slots=tuple(slots))
                state.wardrobe_rows[(character_id, slot_id)] = result
                return result
        return self._prepare_wardrobe_page(character_id, slot_id, page, progress, page_size=page_size)

    def _thumbnail_get(self, key):
        with self._lock:
            cell = self._thumbnail_cache.pop(key, None)
            if cell is not None:
                self._thumbnail_cache[key] = cell
                size = cell.thumbnail.width * cell.thumbnail.height * 4 if cell.thumbnail is not None else 0
                reservation = self._resource_budget.try_reserve(size, purpose="thumbnail view copy") if size and self._resource_budget is not None else nullcontext()
                if reservation is None:
                    return None
                with reservation:
                    return replace(cell, thumbnail=cell.thumbnail.copy() if cell.thumbnail is not None else None)
        return None

    def _thumbnail_put(self, key, cell):
        size = cell.thumbnail.width * cell.thumbnail.height * 4 if cell.thumbnail is not None else 0
        reservation = self._resource_budget.try_reserve(size, purpose="thumbnail cache copy") if size and self._resource_budget is not None else nullcontext()
        if reservation is None:
            return cell
        with reservation:
            stored = replace(cell, thumbnail=cell.thumbnail.copy() if cell.thumbnail is not None else None)
        with self._lock:
            previous = self._thumbnail_cache.pop(key, None)
            if previous and previous.thumbnail is not None:
                self._thumbnail_bytes -= previous.thumbnail.width * previous.thumbnail.height * 4
            if size <= self.max_thumbnail_cache_bytes:
                self._thumbnail_cache[key] = stored
                self._thumbnail_bytes += size
            while self._thumbnail_bytes > self.max_thumbnail_cache_bytes or len(self._thumbnail_cache) > 2048:
                _, old = self._thumbnail_cache.popitem(last=False)
                if old.thumbnail is not None:
                    self._thumbnail_bytes -= old.thumbnail.width * old.thumbnail.height * 4
        return cell

    @staticmethod
    def _fit_thumbnail(pixels, size=(80, 96)):
        from PIL import Image
        bounds = pixels.getbbox()
        result = Image.new("RGBA", size)
        if bounds:
            visible = pixels.crop(bounds)
            scale = min((size[0] - 8) / visible.width, (size[1] - 8) / visible.height)
            visible = visible.resize((max(1, round(visible.width * scale)), max(1, round(visible.height * scale))), Image.Resampling.NEAREST)
            result.alpha_composite(visible, ((size[0] - visible.width) // 2, (size[1] - visible.height) // 2))
        return result

    def _wardrobe_item_thumbnail(self, character_id, item, progress=None):
        from PIL import Image
        from .wardrobe import layer_weight
        state = self._ready_state(character_id)
        key = (str(state.root), "wardrobe", item.id)
        cached = self._thumbnail_get(key)
        if cached is not None:
            return replace(cached, group_id=item.style_id or item.id, color_id=item.color_id,
                           notes=tuple(dict.fromkeys((*cached.notes, item.grouping_evidence))) if item.grouping_evidence else cached.notes)
        images, components, notes = {}, [], []
        status, index, thumbnail = "empty", None, None
        try:
            for name in item.entry_names:
                components.append((self._open_image(state, item.archive_id, name, images), name))
            count = max((image.frame_count for image, name in components), default=0)
            indices = tuple(dict.fromkeys(i for i in (0, 4, 12, 33, *range(min(count, 16))) if i < count))
            for source_index in indices:
                crops = []
                for image, name in sorted(components, key=lambda item: layer_weight(item[1])):
                    if source_index >= image.frame_count:
                        continue
                    info = image.frame_info(source_index)
                    if info.width * info.height > 4 * 1024 * 1024:
                        raise ReaderError("單張時裝來源超過縮圖解碼大小界限。")
                    if self._offcanvas_avatar_placeholder(image, info):
                        continue
                    decoded = self._read_source_frame(image, source_index)
                    if decoded.image.getbbox():
                        crops.append(decoded)
                if not crops:
                    continue
                left, top = min(crop.x for crop in crops), min(crop.y for crop in crops)
                right, bottom = max(crop.x + crop.image.width for crop in crops), max(crop.y + crop.image.height for crop in crops)
                if (right - left) * (bottom - top) > 4 * 1024 * 1024:
                    raise ReaderError("時裝縮圖裁片超過預覽大小界限。")
                composite = Image.new("RGBA", (max(1, right - left), max(1, bottom - top)))
                for crop in crops:
                    composite.alpha_composite(crop.image, (crop.x - left, crop.y - top))
                thumbnail = self._fit_thumbnail(composite)
                status, index = "ok", source_index
                break
            if status == "empty":
                notes.append("已檢查的代表姿勢沒有可見部件像素；來源表仍可選取。")
        except (ReaderError, ImgError, NpkError, IndexError, OSError) as exc:
            status = "unsupported"
            notes.append("此部件的縮圖尚未能讀取：" + str(exc))
        finally:
            for image in images.values():
                image.clear_cache()
        if item.grouping_evidence:
            notes.append(item.grouping_evidence)
        notes.append("此圖來自實際部件裁片；尚未證實與商店 icon 表的索引對應。")
        cell = ThumbnailCell(item.id, item.label, thumbnail, status, item.source_paths, index,
                             item.id, item.style_id or item.id, item.color_id, "component_fallback", tuple(notes))
        return self._thumbnail_put(key, cell)

    def wardrobe_page(self, character_id, slot_id, page=0, page_size=16, progress=None):
        if type(page_size) is not int or page_size not in (16, 32) or type(page) is not int or page < 0:
            raise ReaderError("時裝選款使用每頁 16 或 32 格與非負頁碼。")
        rows_per_page = page_size // 4
        rows = self._wardrobe_color_rows(character_id, slot_id, progress)
        pages = max(1, (len(rows) + rows_per_page - 1) // rows_per_page)
        page = min(page, pages - 1)
        rows = self._prepare_wardrobe_page(character_id, slot_id, page, progress, page_size=page_size)
        pages = max(1, (len(rows) + rows_per_page - 1) // rows_per_page)
        items = []
        for row_index in range(page * rows_per_page, (page + 1) * rows_per_page):
            row = rows[row_index] if row_index < len(rows) else (None,) * 4
            for color, item in enumerate(row):
                if item is None:
                    items.append(ThumbnailCell("", "空位", status="empty_slot", group_id=f"row:{row_index}", color_id=color))
                else:
                    _progress(progress, "讀取本頁時裝縮圖：" + item.label)
                    items.append(self._wardrobe_item_thumbnail(character_id, item, progress))
        return ThumbnailPage(tuple(items), page, page_size, sum(item is not None for row in rows for item in row), len(rows), pages,
            ("本頁配色已核對；缺色留空，特殊款獨立列。分組頁數會隨後續核對更新，所有款式均保留。",),
            not any(item and item.grouping_evidence == "pending" for row in rows for item in row))

    def wardrobe_item_location(self, character_id, slot_id, item_id, progress=None, *, page_size=16):
        if type(page_size) is not int or page_size not in (16, 32):
            raise ReaderError("時裝定位使用每頁 16 或 32 格。")
        rows_per_page = page_size // 4
        while True:
            rows = self._wardrobe_color_rows(character_id, slot_id, progress)
            found = next(((row_index, column) for row_index, row in enumerate(rows)
                          for column, item in enumerate(row) if item and item.id == item_id), None)
            if found is None:
                return 0, -1
            page = found[0] // rows_per_page
            checked = self._prepare_wardrobe_page(character_id, slot_id, page, progress, page_size=page_size)
            located = next((row_index, column) for row_index, row in enumerate(checked)
                           for column, item in enumerate(row) if item and item.id == item_id)
            if located[0] // rows_per_page == page:
                return page, (located[0] % rows_per_page) * 4 + located[1]

    def wardrobe_thumbnails(self, character_id, selections, progress=None):
        wardrobe = self.wardrobe(character_id, progress)
        result = {}
        for slot in wardrobe.slots:
            choice = selections.get(slot.id, wardrobe.default_outfit.get(slot.id, {}))
            item_id = choice.get("item_id")
            if slot.id == "skin" and item_id is None:
                item_id = slot.default_item_id
            item = next((item for item in slot.items if item.id == item_id), None)
            if item is None:
                result[slot.id] = ThumbnailCell("", slot.label, status="unavailable", item_id=item_id,
                    notes=("未選部件，或此來源項目目前不存在。",))
            else:
                result[slot.id] = self._wardrobe_item_thumbnail(character_id, item, progress)
        return result

    def _outfit_choices(self, character_id, outfit, progress=None):
        from .wardrobe import normalize_outfit
        from .wardrobe_state import CharacterWardrobeState, to_outfit
        wardrobe = self.wardrobe(character_id, progress)
        if isinstance(outfit, CharacterWardrobeState):
            if outfit.character_id != character_id or outfit.source_key not in ("", wardrobe.source_key):
                raise ReaderError("這份皮膚／搭配狀態屬於其他角色或來源。")
            slots = {slot.id for slot in wardrobe.slots}
            outfit = {slot: choice for slot, choice in to_outfit(outfit).items() if slot in slots}
        try:
            return normalize_outfit(wardrobe, outfit)
        except ValueError as exc:
            raise ReaderError(str(exc)) from exc

    def _pose_outfit(self, character_id, outfit, apply_outfit, keep_hair, progress=None):
        if type(apply_outfit) is not bool or type(keep_hair) is not bool:
            raise ReaderError("姿勢套裝與頭髮選項必須是開啟或關閉。")
        choices = self._outfit_choices(character_id, outfit, progress)
        if not apply_outfit:
            choices = {slot: {**choice, "enabled": slot == "skin" or
                               (slot == "hair" and keep_hair and choice["item_id"] is not None)}
                       for slot, choice in choices.items()}
        return choices

    def _composite_thumbnail_layers(self, layers):
        from PIL import Image
        layers = tuple(replace(layer, image=self._raster_pixels(layer.image)) for layer in layers)
        left = math.floor(min((layer.x for layer in layers), default=0))
        top = math.floor(min((layer.y for layer in layers), default=0))
        right = math.ceil(max((layer.x + layer.image.width for layer in layers), default=1))
        bottom = math.ceil(max((layer.y + layer.image.height for layer in layers), default=1))
        if right - left > 16_384 or bottom - top > 16_384 or (right - left) * (bottom - top) > 4 * 1024 * 1024:
            raise ReaderError("姿勢組合超過縮圖畫布大小界限。")
        pixels = Image.new("RGBA", (max(1, right - left), max(1, bottom - top)))
        for layer in layers:
            pixels.alpha_composite(layer.image, (round(layer.x - left), round(layer.y - top)))
        return pixels

    def outfit_standing_thumbnail(self, character_id, outfit=None, progress=None):
        """Compose the outfit at a guarded reviewed standing pose, in memory.

        A missing compatible standing template produces an unavailable cell;
        an arbitrary first image is never substituted for a standing pose.
        All selected hidden-slot states apply, including a deliberately hidden
        skin or hair. This is a UI logo, not a new source animation or export.
        """
        from .body_demos import DEMOS, DEMO_NOTE
        state = self._ready_state(character_id)
        choices = self._pose_outfit(character_id, outfit, True, False, progress)
        idle = next(action for action in self.basic_actions(character_id, progress=progress)
                    if action.id.endswith(":idle"))
        if not idle.available:
            return ThumbnailCell("", "站姿套裝預覽", status="unavailable", icon_kind="outfit_standing",
                                 notes=("此來源沒有相符的已核對站姿模板，未以任意圖片索引代替。",))
        route = state.routes[idle.id]
        group = self._character_group(state, character_id)
        index = DEMOS[group.id].idle[0]
        table = self.effective_pose_table(character_id, choices, progress)
        key = (str(state.root), "outfit-standing", character_id, table.id, index,
               json.dumps(choices, sort_keys=True))
        cached = self._thumbnail_get(key)
        if cached is not None:
            return cached
        if table.id != route.archive:
            images = {}
            try:
                template = self._pose_table(character_id, route.archive, progress)
                base = self._open_image(state, template.archive_id, template.entry_name, images)
                selected = self._open_image(state, table.archive_id, table.entry_name, images)
                def standing_shape(image):
                    if index >= image.frame_count:
                        return None
                    info = image.frame_info(index)
                    if info.width * info.height > 4 * 1024 * 1024 or self._offcanvas_avatar_placeholder(image, info):
                        return None
                    return ((info.width, info.height, info.x, info.y, info.canvas_width, info.canvas_height),
                            hashlib.sha256(self._read_source_frame(image, index).image.getchannel("A").tobytes()).hexdigest())
                first, second = standing_shape(base), standing_shape(selected)
                compatible = base.frame_count == selected.frame_count and first is not None and first == second
            except (ReaderError, ImgError, NpkError, IndexError, OSError):
                compatible = False
            finally:
                for image in images.values():
                    image.clear_cache()
            if not compatible:
                cell = ThumbnailCell(table.id, "站姿套裝預覽", status="unavailable", source_paths=table.source_paths,
                    icon_kind="outfit_standing", notes=("所選皮膚與已核對站姿的圖片數／站姿 alpha 形狀或座標未吻合，未套用猜測站姿。",))
                _progress(progress, "所選皮膚的站姿模板尚未核實…")
                return self._thumbnail_put(key, cell)
        try:
            clip = self.load_pose(character_id, table.id, index, progress, outfit=choices)
            pixels = self._composite_thumbnail_layers(clip.frames[0].layers) if clip.frames else None
        except (ReaderError, ImgError, NpkError, IndexError, OSError) as exc:
            cell = ThumbnailCell(table.id + "#IMG" + str(index), "站姿套裝預覽", status="unsupported",
                source_paths=table.source_paths, image_index=index, icon_kind="outfit_standing", notes=(str(exc),))
            _progress(progress, "套裝站姿縮圖尚未能讀取…")
            return self._thumbnail_put(key, cell)
        visible = pixels is not None and pixels.getbbox()
        partial = any(any(word in note for word in ("缺圖", "未能讀取", "無法解碼")) for note in clip.notes)
        status = "partial" if visible and partial else "ok" if visible else "empty" if clip.frames else "unsupported"
        cell = ThumbnailCell((clip.body_sheet_id or route.archive) + "#IMG" + str(index), "站姿套裝預覽",
            self._fit_thumbnail(pixels) if visible else None, status, clip.source_paths, image_index=index,
            icon_kind="outfit_standing", notes=(DEMO_NOTE, "套裝站姿合成縮圖；只在記憶體快取，不儲存遊戲圖片。",
                "站姿模板：" + route.archive + "；實際皮膚：" + table.id) + clip.notes)
        _progress(progress, "套裝站姿縮圖已就緒…")
        return self._thumbnail_put(key, cell)

    def pose_page(self, character_id, body_sheet_id, page=0, page_size=16, progress=None, *,
                  outfit=None, apply_outfit=None, keep_hair=False):
        if type(page) is not int or page < 0 or type(page_size) is not int or not 1 <= page_size <= 64:
            raise ReaderError("姿勢分頁的頁碼或大小不正確。")
        if apply_outfit is not None:
            outfit = self._pose_outfit(character_id, outfit, apply_outfit, keep_hair, progress)
        elif keep_hair:
            outfit = self._pose_outfit(character_id, outfit, False, True, progress)
        state = self._ready_state(character_id)
        table = self._pose_table(character_id, body_sheet_id, progress)
        if outfit is not None:
            table = self.effective_pose_table(character_id, outfit, progress)
        pages = max(1, (table.frame_count + page_size - 1) // page_size)
        if page >= pages:
            raise ReaderError(f"{table.label} 只有索引 0–{table.frame_count - 1}；此頁從索引 {page * page_size} 開始，未改用其他索引。")
        indices = tuple(range(page * page_size, min(table.frame_count, (page + 1) * page_size)))
        rows = self.pose_thumbnail_batch(character_id, table.id, indices, progress, outfit=outfit)
        if self._state is not state:
            raise ReaderError("來源已切換，已停止先前的姿勢縮圖。")
        return ThumbnailPage(rows, page, page_size, table.frame_count, (table.frame_count + 3) // 4, pages,
                             ("原始切片；空片與不支援項保留原索引，不推導原始動作或時間。",))

    def pose_thumbnail_batch(self, character_id, body_sheet_id, indices, progress=None, *,
                             outfit=None, apply_outfit=None, keep_hair=False):
        """Exact bounded indices with a frozen outfit and cancellable cache writes.

        Scheduling initial/next windows belongs to the UI. Each call retains the
        caller's index order and never reads later mutable wardrobe selections.
        """
        if not isinstance(indices, (list, tuple)) or not 1 <= len(indices) <= 64 or any(type(index) is not int or index < 0 for index in indices):
            raise ReaderError("姿勢縮圖批次需明確提供 1–64 個非負整數索引。")
        indices, outfit = tuple(indices), deepcopy(outfit)
        state = self._ready_state(character_id)
        if apply_outfit is not None:
            outfit = self._pose_outfit(character_id, outfit, apply_outfit, keep_hair, progress)
        elif keep_hair:
            outfit = self._pose_outfit(character_id, outfit, False, True, progress)
        table = self._pose_table(character_id, body_sheet_id, progress)
        if outfit is not None:
            outfit = self._outfit_choices(character_id, outfit, progress)
            table = self.effective_pose_table(character_id, outfit, progress)
        if any(index >= table.frame_count for index in indices):
            raise ReaderError(f"{table.label} 只有索引 0–{table.frame_count - 1}；批次索引越界，未改用鄰近圖片。")
        frozen_key = json.dumps(outfit, sort_keys=True, separators=(",", ":")) if outfit is not None else "body-only"
        def checkpoint(message):
            _progress(progress, message)
            if self._state is not state:
                raise ReaderError("來源已切換，已停止先前的姿勢縮圖。")
        checkpoint("準備姿勢縮圖批次…")
        reservation = self._resource_budget.try_reserve(len(indices) * 80 * 96 * 8, purpose="pose thumbnail batch") if self._resource_budget is not None else nullcontext()
        if reservation is None:
            raise ReaderError("共享記憶體目標暫無姿勢縮圖批次的空間；既有縮圖與目前畫面保留。")
        images = {}
        rows = []
        try:
            with reservation:
                image = self._open_image(state, table.archive_id, table.entry_name, images)
                avatar_layers, avatar_notes = None, ()
                anchor = self._anchor(image)
                for position, index in enumerate(indices):
                    checkpoint(f"讀取姿勢縮圖 IMG {index} · {position + 1}/{len(indices)}")
                    key = (str(state.root), "pose", character_id, table.id, index, frozen_key)
                    cached = self._thumbnail_get(key)
                    if cached is not None:
                        rows.append(cached)
                        continue
                    source = table.source_paths[0] + "#IMG" + str(index)
                    sources, render_notes = (source,), []
                    try:
                        info = image.frame_info(index)
                        if info.width * info.height > 4 * 1024 * 1024:
                            raise ReaderError("此切片超過縮圖解碼大小界限。")
                        if outfit is not None:
                            if avatar_layers is None:
                                avatar_layers, avatar_notes = self._avatar_layers(state, character_id, image,
                                    table.source_paths[0], images, checkpoint, outfit)
                            render_notes.extend(avatar_notes)
                            specs = self._avatar_specs(avatar_layers, index, render_notes)
                            plans = [(None, index, specs, index)]
                            budget_note = self._budget_note(plans)
                            if budget_note:
                                raise ReaderError(budget_note)
                            frames, decode_notes = self._decode(plans, anchor, checkpoint)
                            render_notes.extend(decode_notes)
                            pixels = self._composite_thumbnail_layers(frames[0].layers) if frames else None
                            sources = tuple(dict.fromkeys((source, *(layer.source for frame in frames for layer in frame.layers))))
                        elif self._offcanvas_avatar_placeholder(image, info):
                            pixels = None
                        else:
                            pixels = self._read_source_frame(image, index).image
                        visible = pixels is not None and pixels.getbbox()
                        cell = ThumbnailCell(table.id + "#IMG" + str(index), str(index),
                            self._fit_thumbnail(pixels) if visible else None, "ok" if visible else "empty", sources,
                            image_index=index, icon_kind="body_slice", notes=("原始圖片索引；原始動作時長未知。",) + tuple(dict.fromkeys(render_notes)))
                    except (ReaderError, ImgError, NpkError, IndexError, OSError) as exc:
                        cell = ThumbnailCell(table.id + "#IMG" + str(index), str(index), status="unsupported",
                            source_paths=(source,), image_index=index, icon_kind="body_slice", notes=(str(exc),))
                    checkpoint(f"已準備姿勢縮圖 IMG {index} · {position + 1}/{len(indices)}")
                    with self._lock:
                        if self._state is not state:
                            raise ReaderError("來源已切換，已停止先前的姿勢縮圖。")
                        rows.append(self._thumbnail_put(key, cell))
        finally:
            for image in images.values():
                image.clear_cache()
        return tuple(rows)

    def pose_library(self, character_id: str, progress: Progress = None) -> tuple[PoseTable, ...]:
        """All same-character skin tables, each with its actual index bound."""
        state = self._ready_state(character_id)
        with self._lock:
            cached = state.pose_tables.get(character_id)
        if cached is not None:
            return cached
        group = self._character_group(state, character_id)
        if group is None:
            return ()
        tables = []
        skin = next((slot for slot in self.wardrobe(character_id, progress).slots if slot.id == "skin"), None)
        entries = [(item.archive_id, name) for item in (skin.items if skin else ()) for name in item.entry_names]
        for archive_id, name in entries:
            archive = self._archive(state, archive_id)
            entry = archive.entry(name)
            _progress(progress, "核對身體圖片表：" + PurePosixPath(entry.name).name)
            images = {}
            try:
                image = self._open_image(state, archive_id, entry, images)
                tables.append(PoseTable(archive_id + "::" + entry.name,
                    PurePosixPath(entry.name).name, image.frame_count, archive_id, entry.name,
                    (str(archive.path) + "::" + entry.name,), True,
                    ("原始圖片索引資源庫；圖片表順序不代表原生動作順序或時長。",)))
            except (ReaderError, ImgError, NpkError):
                # An unreadable table is not silently assigned the neighbouring
                # table's dimensions or indices.
                tables.append(PoseTable(archive_id + "::" + entry.name,
                    PurePosixPath(entry.name).name + "（格式未支援）", 0, archive_id, entry.name,
                    (str(archive.path) + "::" + entry.name,), True, ("這份圖片表未能讀取，索引範圍未知。",)))
            finally:
                for image in images.values():
                    image.clear_cache()
        result = tuple(tables)
        with self._lock:
            state.pose_tables[character_id] = result
        return result

    def basic_actions(self, character_id: str, job_id: str = "", progress: Progress = None) -> tuple[Action, ...]:
        """Source-bound reviewed preview templates, separate from skill routes."""
        from .body_demos import DEMOS, DEMO_LABELS, DEMO_NOTE
        from .job_variants import basic_change_evidence, profile_for_job, profile_detail, profile_evidence
        state = self._ready_state(character_id)
        profile = profile_for_job(job_id)
        if profile:
            action_id = "basic-placeholder:" + job_id
            detail = profile_detail(profile)
            state.routes[action_id] = _Route(action_id, character_id, "普通攻擊／狀態入口", "basic_placeholder",
                source_paths=tuple(source["permalink"] for source in profile["sources"]), notes=(detail,))
            return (Action(action_id, "普通攻擊／狀態入口 · 待製作", "基礎動作入口", False, detail,
                "deferred_by_user", basic_changed=profile["body_animation_change_supported"],
                change_evidence=profile_evidence(profile)),)
        group = self._character_group(state, character_id)
        demo = DEMOS.get(group.id) if group else None
        table = None
        if demo:
            table = next((item for item in self.pose_library(character_id, progress)
                          if item.archive_id == group.skin_archive
                          and PurePosixPath(item.entry_name).name.casefold() == demo.entry_basename
                          and item.frame_count == demo.frame_count), None)
            if table and demo.entry_sha256:
                digest_key = table.archive_id, table.entry_name
                if digest_key not in state.entry_digests:
                    archive = self._archive(state, table.archive_id)
                    entry = archive.entry(table.entry_name)
                    state.entry_digests[digest_key] = hashlib.sha256(archive.read_range(entry, 0, entry.length)).hexdigest()
                if state.entry_digests[digest_key] != demo.entry_sha256:
                    table = None
        actions = list(state.shared_basic_actions.get(character_id, ()))
        shared_kinds = {"crouch" for action in actions if action.id.endswith(":365")}
        for kind, label in DEMO_LABELS.items():
            if kind in shared_kinds:
                continue
            action_id = f"basic-demo:{character_id}:{kind}"
            indices = getattr(demo, kind) if demo and table else ()
            available = bool(indices)
            detail = (DEMO_NOTE + f"\n來源：{table.id}\n圖片索引：" + ", ".join(map(str, getattr(demo, kind)))
                      if available else "尚未取得此基本動作的可核對來源映射；沒有套用相鄰索引或其他角色的範圍。")
            changes = basic_change_evidence(job_id, kind)
            if kind == "attack":
                available = False
                detail = "普通攻擊動畫依本次要求延後；保留按鈕與差異標記，未將其他技能或索引範圍當成普通攻擊。"
            if changes:
                detail += "\n此轉職的普通攻擊有公開來源證明變更，實際攻擊序列仍須獨立核對。"
            actions.append(Action(action_id, label + (" · 待製作" if kind == "attack" else " · 預覽模板"), "基礎動作演示", available, detail,
                                  basic_changed=bool(changes), change_evidence=changes))
            state.routes[action_id] = _Route(action_id, character_id, label, "basic_demo", archive=table.id if available else "",
                source_paths=table.source_paths if table else (), notes=(detail,))
        return tuple(actions)

    def _basic_demo_clip(self, state: _State, route: _Route, character: str, progress: Progress, outfit=None) -> Clip:
        from .body_demos import DEMOS, DEMO_NOTE
        group = self._character_group(state, character)
        demo = DEMOS.get(group.id) if group else None
        if not demo or not route.archive:
            return Clip(route.label, (), notes=route.notes, timing_source="preview_only", sequence_source="visual_template")
        kind = route.id.rsplit(":", 1)[1]
        if kind == "attack":
            return Clip(route.label, (), notes=route.notes, timing_source="preview_only", sequence_source="deferred_by_user")
        preview = 90 if kind == "run" else 120 if kind == "idle" else 100
        definition = {"label": route.label + " · 已核對預覽模板", "body_sheet_id": route.archive,
                      "frames": [{"image_index": index, "duration_ms": preview} for index in getattr(demo, kind)]}
        clip = self.build_custom_clip(character, definition, progress, outfit=outfit)
        for frame in clip.frames:
            frame.duration_ms = None
            frame.preview_duration_ms = preview
            frame.local_segment_index = None
        return replace(clip, duration_ms=None, timing_source="preview_only", preview_frame_ms=preview,
            sequence_source="visual_template", notes=route.notes + (DEMO_NOTE, f"每張 {preview} ms 僅為可編輯預覽節奏，原始時長未知。") +
            tuple(note for note in clip.notes if "本機自建" not in note))

    def _archive(self, state: _State, name: str) -> NpkArchive:
        path = state.files.get(name.casefold())
        if path is None:
            raise ReaderError(f"找不到圖片包：{name}")
        cache_key = str(path).casefold()
        signature = self._file_signature(path)
        with self._lock:
            if cache_key in self._archives:
                result = self._archives.pop(cache_key)
                if self._archive_signatures.get(cache_key) == signature:
                    self._archives[cache_key] = result
                    return result
                result.close()
        try:
            result = NpkArchive(path)
        except (OSError, NpkError) as exc:
            raise ReaderError(f"圖片包索引讀取失敗：{path.name}。檔案可能不完整，或其格式尚未支援。") from exc
        with self._lock:
            self._archives[cache_key] = result
            self._archive_signatures[cache_key] = signature
            while len(self._archives) > self.max_archive_cache:
                previous_key, previous = self._archives.popitem(last=False)
                self._archive_signatures.pop(previous_key, None)
                previous.close()
        return result

    def _script_catalog(self, root: Path, progress: Progress):
        from .catalog import Catalog
        from .pvf import PvfFormatError, ScriptFormatError
        with self._lock:
            scripts_root = self._scripts_root
        candidates = ([scripts_root] if scripts_root else []) + [root / "Script.pvf"]
        notes = []
        for path in candidates:
            if path is None or not path.exists():
                continue
            _progress(progress, "讀取外部角色腳本…" if path == scripts_root else "檢查遊戲角色腳本格式…")
            try:
                catalog = Catalog(path)
                characters = catalog.characters()
                if characters:
                    return catalog, characters, notes
                notes.append("這份腳本來源沒有可辨識的角色登錄，圖片資源仍可瀏覽。")
            except PvfFormatError:
                notes.append("目前安裝的 Script.pvf 使用尚未支援的容器格式；原生技能編排及原始幀延遲未解析。")
            except (OSError, ScriptFormatError, ValueError, KeyError):
                notes.append("腳本來源含有尚未支援或不完整的資料，未從檔名推測職業與技能編排。")
        if not notes:
            notes.append("未找到可讀取的角色腳本；職業與原始動作時長未解析。可另選已解出的文字腳本資料夾。")
        return None, (), notes

    def _image_actions(self, state: _State, character_id: str, group: _Group) -> tuple[Action, ...]:
        archive_id = group.skin_archive
        actions = [Action("npk:" + archive_id, "基礎身體圖片表", "圖片表", True,
                          "瀏覽身體原始圖片索引與基本服裝對照，並非已解析的站立或攻擊動作。")]
        state.routes[actions[0].id] = _Route(actions[0].id, character_id, actions[0].label,
                                           "sheet", archive_id)
        prefix = f"sprite_character_{group.family}_effect_"
        effect_names = []
        for name in state.files:
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix):-4]
            # DFO uses an 'at' prefix for the counterpart gender's effect names.
            # 'attack' is an ordinary base-gender word, not that prefix.
            counterpart = suffix.startswith("at") and not suffix.startswith("attack")
            if counterpart == group.at:
                effect_names.append((suffix, name))
        for suffix, name in sorted(effect_names):
            action_id = "npk:" + name
            label = "效果圖片表 · " + suffix
            state.routes[action_id] = _Route(action_id, character_id, label, "sheet", name,
                notes=("效果分類取自圖片包檔名，尚未核實與哪項技能或職業對應。",))
            actions.append(Action(action_id, label, "效果圖片表", True,
                                  "來源為實際 NPK 圖片包；檔名不視為已核實的技能名稱或播放順序。"))
        return tuple(actions)

    def _public_characters(self, state: _State, matched_groups: set[str], notes: list[str],
                           progress: Progress, character_id: str = "") -> list[Character]:
        from .public_catalog import PublicCatalog
        try:
            public = state.public_catalog or PublicCatalog(state.root)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError):
            notes.append("既有公開技能目錄缺少或格式不完整，仍保留原始圖片資源瀏覽。")
            return []
        state.public_catalog = public
        result = []
        skill_ids = set()
        for number, character in enumerate(public.characters()):
            if character_id and character.id != character_id:
                continue
            _progress(progress, f"整理公開職業技能 {number + 1}/{len(public.characters())}：{character.name}")
            group = state.groups.get(_PUBLIC_BODY_GROUPS.get(character.key, ""))
            if group and character.family != group.family:
                group = None
            image_actions = ()
            if group:
                state.character_groups[character.id] = group
                matched_groups.add(group.id)
                image_actions = self._image_actions(state, character.id, group)
            jobs = []
            source_jobs = public.jobs(character)
            base_job = next((job for job in source_jobs if job.name_en == character.key), None)
            common = public.common_skills()
            base_skills = public.skills(character, base_job) if base_job else ()
            inherited_ids = {skill.pageid for skill in (*base_skills, *common)}
            shared_basics = []
            for job in source_jobs:
                actions = []
                if image_actions:
                    body = image_actions[0]
                    actions.append(Action(body.id, "基礎身體圖片表（角色共用，非此技能）", body.kind, True,
                                          "此圖片表屬於目前角色，供圖片瀏覽；未建立此職業或技能的動作對應。"))
                is_base = job.name_en == character.key
                own_skills = public.skills(character, job)
                skill_rows = {skill.pageid: skill for skill in ((*own_skills, *common) if is_base else
                              tuple(skill for skill in own_skills if skill.pageid not in inherited_ids))}
                for skill in skill_rows.values():
                    action_id = f"public-skill:{character.key}:{skill.pageid}"
                    detail = public.detail(skill)
                    recordings = public.replay_candidates(skill, character)
                    compatible = []
                    excluded = []
                    for candidate in public.resource_candidates(skill):
                        good, reason = public.candidate_compatible(candidate, character)
                        if good and candidate.npk.casefold() in state.files:
                            compatible.append(candidate)
                        elif not good:
                            excluded.append(candidate.npk + "：" + reason)
                    if recordings or compatible:
                        detail = detail.replace("沒有可播放序列。", "可檢視以下獨立來源；這不代表已還原完整技能狀態機。")
                    for recording in recordings:
                        detail += "\n客戶端錄製入口：" + recording.relative_path + "；" + recording.evidence + "；選取後才驗證格式及錄製內容。"
                    if excluded:
                        detail += "\n已排除不相符名稱候選：" + "；".join(excluded)
                    state.routes[action_id] = _Route(action_id, character.id, skill.name, "public_skill",
                        source_paths=(skill.source_path, skill.source_url), notes=(detail,), public_skill=skill, public_owner=character.key)
                    kind = "技能錄製入口" if recordings else "技能候選圖表" if compatible else "公開技能"
                    action = Action(action_id, skill.name, kind, bool(recordings or compatible), detail,
                        "recording_pending" if recordings else "image_candidate" if compatible else "metadata_only",
                        len(recordings) + len(compatible))
                    if skill.pageid == 365 and "active" in skill.type.casefold():
                        shared_basics.append(replace(action, label="下蹲 · " + skill.name,
                            kind="基礎動作錄製", detail=detail + "\n完整來源錄製入口；不裁切或虛構起蹲分段。"))
                    else:
                        actions.append(action)
                    skill_ids.add(skill.pageid)
                jobs.append(Job(job.id, job.name, tuple(actions)))
            state.shared_basic_actions[character.id] = tuple({action.id: action for action in shared_basics}.values())
            if character.key == "Female Mage" and any(job.id == "public:Female Mage|Battle Mage" for job in jobs):
                from .job_variants import TEANA_ACTION_ID, TEANA_JOB_ID, TEANA_EVIDENCE, TEANA_SOURCE_URL, teana_skill
                skill = teana_skill()
                recordings = public.replay_candidates(skill, character)
                detail = "歷史第一覺醒變身；保留完整變身／攻擊錄製，不將其拆成獨立普通攻擊、衝刺或跳躍動作。\n" + "\n".join(TEANA_EVIDENCE)
                state.routes[TEANA_ACTION_ID] = _Route(TEANA_ACTION_ID, character.id, skill.name, "public_skill",
                    source_paths=(skill.source_path, TEANA_SOURCE_URL), notes=(detail,), public_skill=skill, public_owner=character.key)
                action = Action(TEANA_ACTION_ID, "Teana 變身 · 完整錄製", "歷史變身錄製", bool(recordings), detail,
                                "recording_pending" if recordings else "metadata_only", len(recordings))
            from .job_variants import PROFILE_FACTS, PROFILE_PREVIEW_PAGES, profile_detail
            for profile in PROFILE_FACTS:
                parent_id = character.id + "|" + profile["parent"]
                if profile["character"] != character.key or not any(job.id == parent_id for job in jobs):
                    continue
                source_ids = {source["page_id"] for source in profile["sources"]}
                preview_page = PROFILE_PREVIEW_PAGES.get(profile["fact_id"])
                related = []
                for pageid in sorted(source_ids):
                    route_id = f"public-skill:{character.key}:{pageid}"
                    route = state.routes.get(route_id)
                    if route is None:
                        continue
                    options, recordings, packages = self._skill_options(state, route)
                    supported = bool(recordings or packages)
                    status = "recording_pending" if recordings else "image_candidate" if packages else "metadata_only"
                    detail = "\n".join(route.notes)
                    if pageid == preview_page and not any(item.match_kind == "reviewed-explicit-fx-reference" for item in recordings.values()):
                        supported, status = False, "profile_source_unverified"
                        detail += "\n此變身狀態目前沒有摘要吻合的已核對錄製，未套用其他來源或普通姿勢。"
                    related.append(Action(route_id, route.label, "狀態相關技能", supported,
                        detail, status,
                        len(recordings) + len(packages)))
                preview_id = f"public-skill:{character.key}:{preview_page}" if preview_page else ""
                if preview_id and not any(action.id == preview_id and action.available for action in related):
                    preview_id = ""
                jobs.append(Job(profile["job_id"], "戰鬥法師 - 第一覺醒" if profile["fact_id"] == "battle-mage-teana" else profile["label"],
                    tuple(related), parent_id, profile["classification"], preview_id, False,
                    tuple(source["permalink"] for source in profile["sources"]), profile_detail(profile)))
            replay_job = self._replay_browser_job(state, character.id, character.key)
            if replay_job:
                jobs.append(replay_job)
            if image_actions:
                jobs.append(Job(character.id + "#images", "圖片資源（未核實技能對應）", image_actions))
            result.append(Character(character.id, character.name, tuple(jobs)))
        notes.append(f"已從既有公開資料讀取 {len(result)} 個角色分類、{len(skill_ids):,} 個非歷史技能頁；有同角色錄製或候選圖表時提供檢視入口，原生 PVF 技能狀態機／姿勢時長仍未解析。")
        notes.append("公開名稱與職業歸屬保留 DFO World Wiki 頁面及修訂來源；名稱候選圖片包不視為實際技能調用。來源許可記錄：CC BY-NC-SA 3.0。")
        notes.append("公開目錄的角色與身體圖片組數不同；缔造者及黑暗武士未套用猜測的共用身體。")
        return result

    def _replay_browser_job(self, state: _State, character_id: str, owner_key: str) -> Job | None:
        from .public_catalog import REPLAY_OWNERS, replay_recordings
        recordings = replay_recordings(state.root, REPLAY_OWNERS.get(owner_key, ""))
        if not recordings:
            return None
        actions = []
        for reference in recordings:
            action_id = "client-recording:" + reference.relative_path
            label = Path(reference.path).stem
            state.routes[action_id] = _Route(action_id, character_id, label, "client_recording",
                source_paths=(reference.path,), notes=(reference.evidence,), replay_reference=reference)
            actions.append(Action(action_id, label, "客戶端錄製", True,
                "此角色資料夾的獨立回放入口；選取時驗證檔案，不將檔名當成已核實的公開技能或職業對應。"))
        return Job(character_id + "#recordings", "技能回放（錄製檔）", tuple(actions))

    @staticmethod
    def _source_key(root):
        return hashlib.sha256(os.path.normcase(os.path.abspath(root)).encode("utf-8")).hexdigest()

    def current_catalog(self) -> CatalogSnapshot:
        state = self._ready_state()
        with self._lock:
            characters = tuple(state.characters.values())
            return CatalogSnapshot(str(state.root), characters, state.notes, self._source_key(state.root),
                                   tuple(character.id for character in characters if character.loaded))

    def character_ready(self, character_id: str) -> bool:
        state = self._ready_state(character_id)
        with self._lock:
            return bool(state.characters.get(character_id) and state.characters[character_id].loaded)

    def open_source(self, root: str | Path, progress: Progress = None) -> CatalogSnapshot:
        """Open shared metadata and unloaded character headers, without IMG IO.

        Call ensure_character for selected roles. The original scan method is
        the compatible convenience operation for callers needing every job.
        """
        game_root = Path(root)
        if game_root.name.casefold() == "imagepacks2":
            image_root, game_root = game_root, game_root.parent
        else:
            image_root = game_root / "ImagePacks2"
        if not game_root.is_dir() or not image_root.is_dir():
            raise ReaderError("找不到 ImagePacks2 資料夾，請選擇 DFO 遊戲安裝資料夾。")
        _progress(progress, "讀取圖片包檔名，尚未載入貼圖內容…")
        files: dict[str, Path] = {}
        try:
            with os.scandir(image_root) as items:
                for i, item in enumerate(items):
                    if item.name.lower().endswith(".npk") and item.is_file():
                        files[item.name.casefold()] = Path(item.path)
                    if i and i % 500 == 0:
                        _progress(progress, f"已辨識 {len(files):,} 個圖片包檔名…")
        except OSError as exc:
            raise ReaderError("無法讀取圖片包目錄，請確認網路資料夾已連線且可存取。") from exc
        groups = {}
        for name in files:
            match = _SKIN.fullmatch(name)
            if not match:
                continue
            family, counterpart = match.groups()
            at = counterpart is not None
            group_id = ("at" if at else "") + family
            labels = _FAMILIES.get(family, (family, "at " + family))
            groups[group_id] = _Group(group_id, family, at, labels[int(at)], name)
        state = _State(game_root, files, groups, {})
        catalog, source_characters, notes = self._script_catalog(game_root, progress)
        state.catalog = catalog
        matched_groups = set()
        if catalog is not None:
            for character in source_characters:
                state.characters[character.id] = Character(character.id, character.name, loaded=False)
                state.character_sources[character.id] = character
                state.character_kinds[character.id] = "script"
                group = groups.get(_key(character.key))
                if group:
                    state.character_groups[character.id] = group
                    matched_groups.add(group.id)
        else:
            from .public_catalog import PublicCatalog
            try:
                public = PublicCatalog(state.root)
            except FileNotFoundError:
                public = None
            except (OSError, ValueError, KeyError, TypeError):
                public = None
                notes.append("既有公開技能目錄缺少或格式不完整，仍保留原始圖片資源瀏覽。")
            state.public_catalog = public
            if public is not None:
                for character in public.characters():
                    state.characters[character.id] = Character(character.id, character.name, loaded=False)
                    state.character_sources[character.id] = character
                    state.character_kinds[character.id] = "public"
                    group = groups.get(_PUBLIC_BODY_GROUPS.get(character.key, ""))
                    if group and character.family == group.family:
                        state.character_groups[character.id] = group
                        matched_groups.add(group.id)
                notes.extend(("公開職業／技能保留原資料歸屬，依選取角色整理入口；未重建原生 PVF 技能狀態機或姿勢時長。",
                              "公開資料來源：DFO World Wiki；CC BY-NC-SA 3.0。名稱候選圖表不視為實際技能調用。"))
        for group in sorted(groups.values(), key=lambda g: (list(_FAMILIES).index(g.family) if g.family in _FAMILIES else 100, g.at)):
            if group.id not in matched_groups:
                state.character_groups[group.id] = group
                state.characters[group.id] = Character(group.id, group.label, loaded=False)
                state.character_kinds[group.id] = "images"
        notes.append(f"已辨識 {len(files):,} 個圖片包、{len(state.characters)} 個角色分類；按角色載入索引，貼圖選取後讀取，來源檔案不會被修改。")
        state.notes = tuple(dict.fromkeys(notes))
        _progress(progress, "角色清單已就緒，準備載入所選角色…")
        with self._lock:
            self._clear_caches()
            self._state = state
        return self.current_catalog()

    def _script_character(self, state, source_character, progress):
        catalog = state.catalog
        group = state.character_groups.get(source_character.id)
        notes = []
        image_actions = self._image_actions(state, source_character.id, group) if group else ()
        jobs = []
        try:
            source_jobs = catalog.jobs(source_character)
            source_actions = catalog.actions(source_character)
            for source_action in source_actions:
                action_id = "ani:" + source_action.id
                state.routes[action_id] = _Route(action_id, source_character.id, source_action.name,
                    "animation", animation_paths=(source_action.animation_path,),
                    source_paths=(source_action.source_path,))
            job_rows = source_jobs or (None,)
            for source_job in job_rows:
                actions = [Action("ani:" + a.id, a.name, "來源動作", True,
                                  "取自角色腳本的明確 ANI 參照。") for a in source_actions]
                for skill in catalog.skills(source_character, source_job):
                    action_id = "skill:" + skill.id
                    reference_only = not skill.animation_paths and bool(skill.referenced_animation_paths)
                    animation_paths = tuple(dict.fromkeys((*skill.animation_paths, *skill.referenced_animation_paths)))
                    available = bool(animation_paths)
                    detail = ("來源技能明確引用的動畫可分別檢視，未模擬技能狀態編排或速度修正。" if available else
                              "被動技能，沒有可播放的來源動畫。" if skill.status == "passive" else
                              "技能由動態腳本控制，目前未執行遊戲狀態機，沒有已核實的播放序列。")
                    if reference_only:
                        detail = "本地ACT/OBJ明示引用的ANI可逐份檢視；沒有串接分支，也沒有執行ACT控制／偏移／技能編排。請明確選擇一份來源動畫。"
                    detail += "\n" + "\n".join(skill.raw_details.get("local_reference_diagnostics", ()))
                    traversed = tuple(reference.resolved_path for reference in skill.reference_graph if reference.resolved_path)
                    state.routes[action_id] = _Route(action_id, source_character.id, skill.name,
                        "animation", animation_paths=animation_paths,
                        source_paths=tuple(dict.fromkeys((skill.source_path, *skill.script_paths, *traversed))), notes=(detail,),
                        script_skill=skill, reference_only=reference_only)
                    actions.append(Action(action_id, skill.name, "來源技能", available, detail))
                jobs.append(Job(source_job.id if source_job else source_character.id + "#unresolved",
                                source_job.name if source_job else "職業資料未解析", tuple(actions)))
        except (ValueError, KeyError, OSError):
            notes.append(f"{source_character.name} 的部分職業或技能來源尚未解析。")
        from .public_catalog import REPLAY_OWNERS
        owner_key = next((key for key, folder in REPLAY_OWNERS.items()
                          if _key(source_character.key) in (_key(key), _key(folder))), "")
        replay_job = self._replay_browser_job(state, source_character.id, owner_key)
        if replay_job:
            jobs.append(replay_job)
        if image_actions:
            jobs.append(Job(source_character.id + "#images", "圖片資源（未按職業分類）", image_actions))
        return Character(source_character.id, source_character.name, tuple(jobs))

    def ensure_character(self, character_id: str, progress: Progress = None) -> Character:
        """Build one character's metadata once; never rescan the installation.

        Routes are staged and published together after the final cancellation
        check. Loading an unselected character does not touch other characters.
        Pixel loading remains bounded and explicit in load_pose/thumbnail APIs.
        """
        state = self._ready_state(character_id)
        with self._lock:
            lock = state.character_locks.setdefault(character_id, RLock())
        with lock:
            with self._lock:
                if self._state is not state:
                    raise ReaderError("資料來源已切換，已停止先前角色的載入。")
                header = state.characters[character_id]
                if header.loaded:
                    return header
            _progress(progress, "整理角色索引：" + header.label)
            staged = replace(state, routes={}, character_groups=dict(state.character_groups),
                             shared_basic_actions=dict(state.shared_basic_actions))
            kind = state.character_kinds[character_id]
            if kind == "public":
                character = self._public_characters(staged, set(), [], progress, character_id)[0]
            elif kind == "script":
                character = self._script_character(staged, state.character_sources[character_id], progress)
            else:
                group = state.character_groups[character_id]
                actions = self._image_actions(staged, character_id, group)
                jobs = [Job(character_id + "#images", "職業資料未解析 · 圖片資源", actions)]
                owner = next((key for key, value in _PUBLIC_BODY_GROUPS.items() if value == group.id), "")
                replay_job = self._replay_browser_job(staged, character_id, owner)
                if replay_job:
                    jobs.append(replay_job)
                character = Character(character_id, header.label, tuple(jobs))
            _progress(progress, "角色索引已就緒：" + header.label)
            with self._lock:
                if self._state is not state:
                    raise ReaderError("資料來源已切換，已停止先前角色的載入。")
                state.routes.update(staged.routes)
                state.shared_basic_actions.update(staged.shared_basic_actions)
                for job in character.jobs:
                    state.actions_by_job[job.id] = job.actions
                    state.job_characters[job.id] = character_id
                state.characters[character_id] = character
            return character

    def load_character(self, character_id: str, progress: Progress = None) -> Character:
        return self.ensure_character(character_id, progress)

    def scan(self, root: str | Path, progress: Progress = None) -> CatalogSnapshot:
        """Compatibility API: open once, then prepare all character metadata."""
        snapshot = self.open_source(root, progress)
        for character in snapshot.characters:
            self.ensure_character(character.id, progress)
        return self.current_catalog()

    @staticmethod
    def _probe_key(reference):
        path = Path(reference.path)
        stat = path.stat()
        return str(path).casefold(), stat.st_size, stat.st_mtime_ns

    def _probe_recording(self, state, reference, progress=None):
        from .skill_replay import ReplayFormatError, load_replay
        try:
            key = self._probe_key(reference)
            if key in state.replay_probes:
                return state.replay_probes[key]
            _progress(progress, "驗證技能錄製：" + reference.relative_path)
            replay = self._read_replay(reference.path, progress)
            result = {"supported": True, "frames": len(replay.frames), "version": replay.version, "error": ""}
        except (OSError, ReplayFormatError) as exc:
            result = {"supported": False, "frames": 0, "version": None, "error": type(exc).__name__ + ": " + str(exc)}
            try:
                key = self._probe_key(reference)
            except OSError:
                return result
        state.replay_probes[key] = result
        return result

    def skill_actions(self, character_id, job_id, progress=None, *, verify=True):
        """Classify real skill sources; a candidate image table is not playable."""
        state = self._ready_state(character_id)
        if state.job_characters.get(job_id) != character_id:
            raise ReaderError("這個職業不屬於目前角色。")
        actions = []
        for action in state.actions_by_job.get(job_id, ()):
            route = state.routes.get(action.id)
            if route is None or route.kind not in ("public_skill", "animation") or action.kind == "來源動作":
                continue
            if action.playback_status == "profile_source_unverified":
                actions.append(replace(action, available=False))
                continue
            if route.kind == "animation":
                actions.append(replace(action, playback_status="local_animation_references" if route.reference_only else "playable_animation" if route.animation_paths else "metadata_only",
                                       source_count=len(route.animation_paths)))
                continue
            choices, recordings, packages = self._skill_options(state, route)
            reports = [self._probe_recording(state, reference, progress) for reference in recordings.values()] if verify else []
            if any(report["supported"] for report in reports):
                status = "playable_recording"
            elif recordings and not verify:
                status = "recording_pending"
            elif packages:
                status = "image_candidate"
            elif recordings:
                status = "recording_unsupported"
            else:
                status = "metadata_only"
            diagnostics = tuple(report["error"] for report in reports if not report["supported"])
            detail = action.detail
            if reports:
                detail += f"\n嚴格錄製格式核對：{sum(report['supported'] for report in reports)}/{len(reports)} 可讀；這不等同已還原原生技能或全部混合效果。"
            if diagnostics:
                detail += "\n原始格式診斷：" + "；".join(diagnostics)
            actions.append(replace(action, playback_status=status, source_count=len(recordings) + len(packages),
                available=status not in ("metadata_only", "recording_unsupported"), detail=detail))
        return tuple(actions)

    def _local_asset_index(self, state):
        from .local_index import LocalAssetIndex
        with self._lock:
            if state.local_asset_index is None:
                state.local_asset_index = LocalAssetIndex(state.root, state.files, lambda name: self._archive(state, name))
            return state.local_asset_index

    @staticmethod
    def _unique_icon_entry(archive, name):
        entries = [entry for entry in archive.entries if entry.name.replace("\\", "/").casefold() == name.replace("\\", "/").casefold()]
        if len(entries) != 1:
            raise ReaderError("圖示 IMG 條目缺失或有多份同名來源，沒有自動選取第一份。")
        return entries[0]

    def _original_icon_pixels(self, image, index):
        if not 0 <= index < image.frame_count:
            raise ReaderError(f"來源圖示索引 {index} 不在實際範圍 0–{image.frame_count - 1}，沒有改用鄰近索引。")
        info = image.frame_info(index)
        if any(size < 0 or size > 256 for size in (info.width, info.height, info.canvas_width, info.canvas_height)):
            raise ReaderError("這份圖示的裁片或原始畫布超過 256×256 檢視界限。")
        return self._read_source_frame(image, index).to_canvas().convert("RGBA")

    @staticmethod
    def _script_source_path(source, path):
        root = getattr(source, "root", None)
        return str(root / path) if root is not None else str(getattr(source, "path", "")) + "::" + path

    def _local_script_icon_ref(self, state, route):
        from .local_index import image_path_candidates
        raw = getattr(route.script_skill, "icon_reference", None)
        if raw is None or state.catalog is None:
            return None
        images = {}
        sources = (self._script_source_path(state.catalog.source, raw.source_path),)
        try:
            if hashlib.sha256(state.catalog.source.get_bytes(raw.source_path)).hexdigest() != raw.source_sha256:
                raise ReaderError("技能腳本自建立索引後已變更，請重新掃描；未沿用舊的 [icon] 對應。")
            locations = self._local_asset_index(state).locations(image_path_candidates(raw.image_path))
            if len(locations) != 1:
                raise ReaderError("本地索引沒有唯一的同路徑 IMG 來源；缺失或多個候選均未猜測技能圖示。")
            archive_id, name = locations[0]
            archive_path = state.files[archive_id]
            stat = archive_path.stat()
            stamp = stat.st_size, stat.st_mtime_ns
            cached = state.local_icon_refs.get(route.id)
            if cached and cached[0] is not None and cached[2] == stamp:
                return cached[0]
            if cached and cached[0] is not None:
                with self._lock:
                    previous = self._archives.pop(str(archive_path).casefold(), None)
                if previous is not None:
                    previous.close()
            archive = self._archive(state, archive_id)
            entry = self._unique_icon_entry(archive, name)
            image = self._open_image(state, archive_id, entry, images)
            pixels = self._original_icon_pixels(image, raw.image_index)
            sources += (str(archive.path) + "::" + entry.name + "#IMG" + str(raw.image_index),)
            evidence = (f"來源腳本 [{raw.section}] `{raw.raw_image_path}` {raw.image_index}；保留原始索引。",
                        "腳本 SHA-256: " + raw.source_sha256,
                        "已核對真實 NPK 條目、索引範圍及未修改的原生 RGBA 畫布；不代表已還原技能編排或 K 面板位置。")
            reference = SkillIconRef(archive_id, entry.name, raw.image_index,
                hashlib.sha256(pixels.tobytes()).hexdigest(), "local_script_icon", sources, evidence)
            state.local_icon_refs[route.id] = reference, (), stamp
            return reference
        except (OSError, ValueError, KeyError, IndexError) as exc:
            state.local_icon_refs[route.id] = None, (str(exc),), None
            return None
        finally:
            for image in images.values():
                image.clear_cache()

    def _skill_icon_ref(self, character_id, action_id):
        from .skill_icons import ICON_REFERENCES, ICON_VERIFICATION_METHODS, wiki_icon_ref
        state = self._ready_state(character_id)
        route = state.routes.get(action_id.split("::", 1)[0])
        if not route or route.character != character_id:
            return None
        local = self._local_script_icon_ref(state, route)
        if local is not None:
            return local
        if not route.public_skill:
            return None
        key = route.public_owner, route.public_skill.pageid
        reference = ICON_REFERENCES.get(key)
        if not reference:
            return wiki_icon_ref(route.public_skill.name, route.public_skill.source_url)
        return SkillIconRef(reference["archive_id"], reference["entry_name"], reference["image_index"],
            reference["pixel_sha256"], ICON_VERIFICATION_METHODS.get(key, "unverified"),
            (reference["archive_id"] + "::" + reference["entry_name"], reference["reference_url"]),
            (reference["evidence"], "Wiki reference SHA-1: " + reference["reference_sha1"]))

    def skill_icon(self, character_id, action_id, progress=None) -> ThumbnailCell:
        """Prefer explicit local/native pixels, then existing offline references."""
        from .skill_icons import ICON_REFERENCES
        state = self._ready_state(character_id)
        reference = self._skill_icon_ref(character_id, action_id)
        route = state.routes.get(action_id.split("::", 1)[0])
        if reference is None:
            diagnostics = state.local_icon_refs.get(route.id, (None, (), None))[1] if route else ()
            raw = getattr(route.script_skill, "icon_reference", None) if route else None
            return ThumbnailCell(action_id, "技能圖示未核對", status="unavailable", icon_kind="unverified_skill_icon",
                                 image_index=raw.image_index if raw is not None else None,
                                 source_paths=(self._script_source_path(state.catalog.source, raw.source_path),) if raw is not None and state.catalog is not None else (),
                                 notes=tuple(diagnostics) + ("尚無可核對的來源圖示，不依技能順序猜測 IMG 索引。",))
        if reference.source_kind == "wiki_reference_icon":
            return self._wiki_skill_icon(state, route, action_id, progress)
        metadata = ICON_REFERENCES.get((route.public_owner, route.public_skill.pageid)) if route.public_skill else None
        try:
            stat = state.files[reference.archive_id].stat() if reference.archive_id in state.files else None
        except OSError:
            stat = None
        key = (str(state.root), "skill-icon", reference.archive_id, reference.entry_name,
               reference.image_index, reference.pixel_sha256, (stat.st_size, stat.st_mtime_ns) if stat else None)
        cached = self._thumbnail_get(key)
        if cached is not None and cached.status == "ok":
            return cached
        images = {}
        try:
            archive = self._archive(state, reference.archive_id)
            entry = self._unique_icon_entry(archive, reference.entry_name)
            image = self._open_image(state, reference.archive_id, entry, images)
            pixels = self._original_icon_pixels(image, reference.image_index)
            if (reference.source_kind != "local_script_icon" and (metadata is None or pixels.size != tuple(metadata["size"]))) or hashlib.sha256(pixels.tobytes()).hexdigest() != reference.pixel_sha256:
                raise ReaderError("目前來源圖示的尺寸／原始像素摘要與已核對版本不符；未套用舊圖示映射。")
            result = ThumbnailCell(action_id, route.label, pixels, "ok", reference.source_paths,
                reference.image_index, icon_kind=reference.source_kind, notes=reference.evidence)
        except (OSError, ReaderError, ImgError, NpkError, KeyError, IndexError) as exc:
            result = ThumbnailCell(action_id, route.label, status="unavailable", source_paths=reference.source_paths,
                image_index=reference.image_index, icon_kind=reference.source_kind, notes=(str(exc),))
        finally:
            for image in images.values():
                image.clear_cache()
        if result.status != "ok" and route.public_skill is not None:
            return self._wiki_skill_icon(state, route, action_id, progress, native_diagnostics=result.notes)
        if result.status == "ok":
            self._thumbnail_put(key, result)
        return result

    def _wiki_skill_icon(self, state, route, action_id, progress=None, *, native_diagnostics=()):
        from .wiki_icons import reference_icon
        key = (str(state.root), "wiki-skill-icon", route.character, route.id,
               route.public_skill.name, route.public_skill.source_url)
        cached = self._thumbnail_get(key)
        if cached is not None and cached.status == "ok":
            return cached
        cell = reference_icon(route.public_skill.name, page_url=route.public_skill.source_url, progress=progress, allow_network=False)
        result = replace(cell, id=action_id, label=route.label,
                         notes=cell.notes + tuple("原生圖示診斷：" + str(note) for note in native_diagnostics))
        if result.status == "ok":
            self._thumbnail_put(key, result)
        return result

    def prepare_skill_icons(self, character_id, action_ids, progress=None):
        """Prepare local/script icons and already cached references, offline."""
        from .wiki_icons import prepare_references
        state = self._ready_state(character_id)
        if not isinstance(action_ids, (list, tuple)) or len(action_ids) > 128:
            raise ReaderError("技能圖示預備只接受本次要求的最多128個技能。")
        pairs, diagnostics = [], []
        for action_id in action_ids:
            route = state.routes.get(str(action_id).split("::", 1)[0])
            if not route or route.character != character_id or (route.public_skill is None and route.script_skill is None):
                raise ReaderError("技能圖示預備含有其他角色或未知的技能來源。")
            reference = self._skill_icon_ref(character_id, str(action_id))
            if reference is None and route.script_skill is not None:
                diagnostics.extend(state.local_icon_refs.get(route.id, (None, (), None))[1])
            if route.public_skill is not None and (reference is None or reference.source_kind == "wiki_reference_icon"):
                pairs.append((route.public_skill.name, route.public_skill.source_url))
        if pairs:
            diagnostics.extend(prepare_references(tuple(dict.fromkeys(pairs)), progress=progress, allow_network=False))
        return tuple(dict.fromkeys(diagnostics))

    def local_skill_icon_atlases(self, character_id, progress=None) -> tuple[PoseTable, ...]:
        """Verified native IMG tables, with no skill-to-ordinal assignment."""
        from .skill_icons import ICON_REFERENCES
        from .local_index import image_path_candidates
        state = self._ready_state(character_id)
        with self._lock:
            cached = state.local_icon_tables.get(character_id)
        if cached is not None:
            return cached
        source_character = state.character_sources.get(character_id)
        owner = getattr(source_character, "key", "") or character_id.removeprefix("public:")
        group = state.character_groups.get(character_id)
        candidates = {(row["archive_id"], row["entry_name"]) for (identity, _), row in ICON_REFERENCES.items() if identity == owner}
        # Confirmed on the current installation by v062-actual-local-source-probe.
        # This table's location is not inferred by replacing IMG path separators.
        if owner == "Female Slayer" or (group is not None and group.id == "atswordman"):
            candidates.add(("sprite_character_swordman_effect.npk", "sprite/character/swordman/effect/atskillicon.img"))
        for route in state.routes.values():
            raw = getattr(route.script_skill, "icon_reference", None)
            if route.character != character_id or raw is None:
                continue
            try:
                if hashlib.sha256(state.catalog.source.get_bytes(raw.source_path)).hexdigest() != raw.source_sha256:
                    continue
                locations = self._local_asset_index(state).locations(image_path_candidates(raw.image_path))
            except (OSError, ValueError, KeyError):
                continue
            if len(locations) == 1:
                candidates.add(locations[0])
        tables = []
        for archive_id, name in sorted(candidates):
            if archive_id not in state.files:
                continue
            images = {}
            _progress(progress, "核對本地原生圖示表：" + PurePosixPath(name).name)
            try:
                archive = self._archive(state, archive_id)
                entry = self._unique_icon_entry(archive, name)
                image = self._open_image(state, archive_id, entry, images)
                tables.append(PoseTable(archive_id + "::" + entry.name, PurePosixPath(entry.name).name,
                    image.frame_count, archive_id, entry.name, (str(archive.path) + "::" + entry.name,), True, _ICON_ATLAS_NOTES))
            except (OSError, ValueError, KeyError, IndexError):
                # No neighbouring table, invented bound or guessed ordinal.
                continue
            finally:
                for image in images.values():
                    image.clear_cache()
        result = tuple(tables)
        with self._lock:
            state.local_icon_tables[character_id] = result
        return result

    def local_skill_icon_page(self, character_id, atlas_id, page=0, page_size=32, progress=None) -> ThumbnailPage:
        """Read a bounded page of original canvases, retaining every index."""
        if type(page) is not int or page < 0 or type(page_size) is not int or not 1 <= page_size <= 64:
            raise ReaderError("圖示索引分頁的頁碼或大小不正確。")
        state = self._ready_state(character_id)
        table = next((table for table in self.local_skill_icon_atlases(character_id, progress) if table.id == atlas_id), None)
        if table is None:
            raise ReaderError("這個圖示表不屬於目前角色的已核對本地來源。")
        pages = max(1, (table.frame_count + page_size - 1) // page_size)
        if page >= pages:
            raise ReaderError("此頁超出實際圖示索引範圍，沒有改用其他頁或圖片。")
        images, cells = {}, []
        try:
            archive = self._archive(state, table.archive_id)
            entry = self._unique_icon_entry(archive, table.entry_name)
            image = self._open_image(state, table.archive_id, entry, images)
            stat = archive.path.stat()
            for index in range(page * page_size, min(table.frame_count, (page + 1) * page_size)):
                _progress(progress, f"讀取本地圖示 IMG {index}／{table.frame_count - 1}")
                key = str(state.root), "local-icon-atlas", table.id, index, stat.st_size, stat.st_mtime_ns
                cached = self._thumbnail_get(key)
                if cached is not None:
                    cells.append(cached)
                    continue
                sources = tuple(source + "#IMG" + str(index) for source in table.source_paths)
                try:
                    pixels = self._original_icon_pixels(image, index)
                    cell = ThumbnailCell(table.id + "#IMG" + str(index), "IMG " + str(index), pixels, "ok",
                        sources, index, icon_kind="local_icon_atlas", notes=_ICON_ATLAS_NOTES)
                except (OSError, ValueError, KeyError, IndexError) as exc:
                    cell = ThumbnailCell(table.id + "#IMG" + str(index), "IMG " + str(index), status="unavailable",
                        source_paths=sources, image_index=index, icon_kind="local_icon_atlas", notes=_ICON_ATLAS_NOTES + (str(exc),))
                cells.append(self._thumbnail_put(key, cell))
        finally:
            for image in images.values():
                image.clear_cache()
        return ThumbnailPage(tuple(cells), page, page_size, table.frame_count, (table.frame_count + 7) // 8, pages, _ICON_ATLAS_NOTES)

    def skill_tree(self, character_id, job_id, progress=None, *, verify=False) -> SkillTree:
        """Local script/cache level and type fields, with native layout unknown."""
        state = self._ready_state(character_id)
        actions = self.skill_actions(character_id, job_id, progress, verify=verify)
        nodes, source_paths = [], []
        for action in actions:
            route = state.routes[action.id]
            skill = route.public_skill
            native = route.script_skill
            if native is not None:
                level = native.required_level
                level_text = str(level) if level is not None else ""
                skill_type = native.raw_details.get("skill_type", "")
                group_id = "passive" if skill_type == "passive" else "active" if skill_type == "active" else "source"
            elif skill is None:
                group_id, level, level_text, skill_type = "source", None, "", "來源技能"
            else:
                text = " ".join((skill.type, *skill.categories)).casefold()
                common = any(owner.get("base") == "Common" or owner.get("base_cn") == "通用技能" for owner in skill.owners)
                group_id = ("common" if common else "tp" if "tp" in text or "upgrade" in text else
                            "awakening" if "awakening" in text else "passive" if "passive" in text else "active")
                level, level_text, skill_type = skill.required_level, skill.level_text, skill.type
            sources = route.source_paths
            source_paths.extend(sources)
            nodes.append(SkillNode(action.id, action.label, level, level_text, skill_type, group_id,
                action.available, action.playback_status, action.source_count, self._skill_icon_ref(character_id, action.id),
                source_paths=sources, detail=action.detail))
        labels = {"common": "通用技能", "active": "主動技能", "passive": "被動技能",
                  "awakening": "覺醒技能", "tp": "TP／強化技能", "source": "來源技能"}
        groups = tuple(Choice(key, label, "public_skill_group") for key, label in labels.items()
                       if any(node.group_id == key for node in nodes))
        order = {group.id: number for number, group in enumerate(groups)}
        nodes.sort(key=lambda node: (node.required_level is None, node.required_level or 0,
                                    order.get(node.group_id, 99), node.label.casefold()))
        return SkillTree(character_id, job_id, tuple(nodes), groups,
            layout_source="local_script_level_reconstruction" if state.catalog is not None else "public_level_reconstruction",
            source_paths=tuple(dict.fromkeys(source_paths)), notes=(
                "依可讀本地腳本或既有本機目錄的學習等級與技能類型排列；未取得原生 K 面板行列或前置連線，未知欄位保留未知。",
                "本地腳本的明示 [icon] 及已核對原生圖示優先；其餘僅讀取已保存且通過校驗的 Wiki 參考，不連線查詢。圖示可用不代表有可播放動作。"))

    def effect_index(self, clip):
        """Exact rendered FX references and indices, never NPK-order animation."""
        grouped = {}
        for frame in clip.frames:
            for layer in frame.layers:
                if layer.kind != "effects" or "#IMG" not in layer.source:
                    continue
                source, suffix = layer.source.split("#IMG", 1)
                match = re.match(r"(\d+)", suffix)
                if match is None or "::" not in source:
                    continue
                archive, entry = source.split("::", 1)
                table_id = Path(archive).name.casefold() + "::" + entry
                data = grouped.setdefault(table_id, {"source": source, "indices": set(), "samples": 0})
                data["indices"].add(int(match.group(1)))
                data["samples"] += 1
        return tuple(EffectReference(table_id, PurePosixPath(table_id.split("::", 1)[1]).name,
            tuple(sorted(data["indices"])), (data["source"],),
            "recorded_draw" if clip.sequence_source == "client_replay" else
            "animation_reference" if clip.sequence_source == "animation_script" else "candidate_table",
            data["samples"]) for table_id, data in sorted(grouped.items()))

    def _open_image(self, state: _State, archive_id: str, entry: ImageEntry | str,
                    images: dict[tuple[str, str], ImgImage]) -> ImgImage:
        archive = self._archive(state, archive_id)
        item = archive.entry(entry)
        key = archive_id.casefold(), item.name.casefold()
        if key not in images:
            try:
                images[key] = archive.image(item, cache_bytes=32 * 1024 * 1024)
            except (OSError, ImgError) as exc:
                raise ReaderError(f"這份圖片表的格式尚未支援或內容不完整：{PurePosixPath(item.name).name}") from exc
        return images[key]

    @staticmethod
    def _default_entry(archive: NpkArchive) -> ImageEntry:
        entries = [entry for entry in archive.entries if entry.name.lower().endswith(".img")]
        if not entries:
            raise ReaderError("這個圖片包沒有可讀取的 IMG 圖片表。")
        for entry in entries:
            if re.search(r"(?:body|skin)0{4}(?:a)?\.img$", entry.name, re.I):
                return entry
        return entries[0]

    def _avatar_layers(self, state: _State, character: str, body: ImgImage,
                       body_source: str, images: dict[tuple[str, str], ImgImage],
                       progress: Progress, outfit=None):
        """Open only selected item components, retaining every source suffix."""
        from .wardrobe import layer_weight, normalize_outfit
        wardrobe = self.wardrobe(character, progress)
        try:
            choices = normalize_outfit(wardrobe, outfit)
        except ValueError as exc:
            raise ReaderError(str(exc)) from exc
        layers, notes = [], list(wardrobe.notes)
        skin = choices.get("skin", {"enabled": True, "item_id": None})
        if skin["enabled"] and skin["item_id"] is None:
            layers.append(("身體", body, "body", body_source, layer_weight(body.name, "skin")))
        for slot in wardrobe.slots:
            choice = choices[slot.id]
            if not choice["enabled"] or choice["item_id"] is None:
                continue
            item = next(item for item in slot.items if item.id == choice["item_id"])
            for name in item.entry_names:
                _progress(progress, "讀取所選時裝：" + item.label)
                try:
                    image = self._open_image(state, item.archive_id, name, images)
                    source = str(state.files[item.archive_id]) + "::" + name
                    label = "身體" if slot.id == "skin" else slot.label + " · " + PurePosixPath(name).name
                    layers.append((label, image, "body" if slot.id == "skin" else "clothes", source, layer_weight(name, slot.id)))
                    if image.frame_count != body.frame_count:
                        notes.append(f"{slot.label} 的 {PurePosixPath(name).name} 有 {image.frame_count} 張，身體有 {body.frame_count} 張；只顯示來源實際存在的相同索引，缺圖不會挪用鄰近圖片。")
                except (ReaderError, NpkError, KeyError):
                    notes.append(f"{slot.label} 的 {PurePosixPath(name).name} 尚未能讀取。")
        layers.sort(key=lambda item: item[4])
        return layers, notes

    @staticmethod
    def _avatar_specs(layers, index: int, notes: list[str]) -> tuple[_LayerSpec, ...]:
        specs = []
        for label, image, kind, source, weight in layers:
            if index < image.frame_count:
                info = image.frame_info(index)
                if (image.version == 4 and info.width == info.height == 1
                        and info.x == info.canvas_width and info.y == 0
                        and info.compression == 6 and info.stored_size == 4):
                    # Actual current avatar files contain this exact placeholder
                    # form. Its crop is wholly outside the declared canvas and
                    # the four-byte marker is not a complete zlib image. Do not
                    # feed it to a general codec or invent a visible pixel.
                    notes.append("來源含原畫布外的 1×1 佔位層，未繪製該不可見裁片；來源項目、索引及其他圖層仍保留。")
                    continue
                specs.append(_LayerSpec(image, index, 0, 0, label, kind, source))
            else:
                notes.append(f"{PurePosixPath(image.name).name} 沒有圖片索引 {index}；保留姿勢並標示缺圖。")
        return tuple(specs)

    @staticmethod
    def _anchor(image: ImgImage) -> tuple[int, int]:
        if not image.frame_count:
            return 0, 0
        first = image.frame_info(0)
        return first.canvas_width // 2, first.canvas_height // 2

    def _budget_note(self, plans: list[tuple[int | None, int, tuple[_LayerSpec, ...], int | None]]) -> str | None:
        total = 0
        atlas_peak = 0
        seen_images = set()
        seen_frames = set()
        for _duration, _index, layers, _image_index in plans:
            for layer in layers:
                info = layer.image.frame_info(layer.index)
                frame_key = id(layer.image), layer.index
                if frame_key not in seen_frames:
                    seen_frames.add(frame_key)
                    total += info.width * info.height * 4
                if id(layer.image) not in seen_images:
                    seen_images.add(id(layer.image))
                    atlas_peak = max(atlas_peak, max((s.width * s.height * 4 for s in layer.image.sprites), default=0))
        required = total + atlas_peak
        if required > self.max_clip_bytes:
            return (f"這份完整資源約需 {required / 1024 / 1024:.1f} MiB 的貼圖空間，超過目前 {self.max_clip_bytes / 1024 / 1024:g} MiB 載入上限；"
                    "為避免記憶體不足，本次未載入任何幀，也未截短來源。請改選上方其他圖片表或較小的動畫參照。")
        return None

    def _decode(self, plans, anchor, progress: Progress):
        frames, notes, errors = [], [], 0
        pixels = {}
        source_frames = [(spec.image, spec.index) for _, _, specs, _ in plans for spec in specs]
        peak = self._retained_decode_peak(source_frames)
        reservation = self._resource_budget.try_reserve(peak, purpose="complete source clip") if peak and self._resource_budget is not None else nullcontext()
        disk_mode = reservation is None
        if disk_mode and not self._resource_budget.read_policy().get("disk_cache_enabled", False):
            raise ReaderError("所有視窗的貼圖記憶體已接近共享目標，磁碟快取未啟用；完整保留目前畫面，這次未載入新動作。")
        with reservation if reservation is not None else nullcontext():
            for number, (duration, source_index, specs, image_index) in enumerate(plans):
                if number % 8 == 0:
                    _progress(progress, f"{'準備暫存貼圖' if disk_mode else '讀取圖片'} {number + 1}/{len(plans)}…")
                layers = []
                for spec in specs:
                    key = id(spec.image), spec.index
                    try:
                        if key not in pixels:
                            if disk_mode:
                                single = self._resource_budget.try_reserve(self._single_decode_peak(spec.image, spec.index), purpose="source clip disk staging")
                                if single is None:
                                    raise ReaderError("共享記憶體目標暫無單張貼圖的解碼空間；完整保留目前畫面，未截短來源。")
                                with single:
                                    try:
                                        decoded = spec.image.get_frame(spec.index)
                                        pixels[key] = self._disk_pixels(decoded.image), decoded.x, decoded.y, decoded.image.size
                                        del decoded
                                    finally:
                                        spec.image.clear_cache()
                            else:
                                decoded = spec.image.get_frame(spec.index)
                                pixels[key] = decoded.image, decoded.x, decoded.y, decoded.image.size
                        payload, x, y, size = pixels[key]
                        layers.append(Layer(spec.name, payload, x + spec.x - anchor[0],
                                            y + spec.y - anchor[1], spec.kind, spec.source + f"#IMG{spec.index}",
                                            image_size=size if disk_mode else None))
                    except (OSError, ImgError, IndexError):
                        errors += 1
                        if errors <= 4:
                            notes.append(f"第 {number + 1} 幀的 {spec.name} 圖層無法解碼，已保留該幀位置並標示缺圖。")
                frames.append(Frame(duration, source_index, tuple(layers), image_index))
        if disk_mode:
            notes.append("為配合所有視窗的共享記憶體目標，貼圖採用有容量上限的本機暫存快取；來源取樣、座標、索引與原始時長完整保留。")
        if errors:
            notes.append(f"共有 {errors} 個來源圖層未能解碼，這份預覽含有缺圖。")
        return tuple(frames), notes

    def _sheet_clip(self, state: _State, route: _Route, selected_entry: str | None,
                    character: str, progress: Progress, outfit=None) -> Clip:
        _progress(progress, "讀取所選圖片包索引…")
        archive = self._archive(state, route.archive)
        variants = tuple(Choice(route.archive + "::" + entry.name, entry.name)
                         for entry in archive.entries if entry.name.lower().endswith(".img"))
        try:
            entry = archive.entry(selected_entry) if selected_entry else self._default_entry(archive)
        except KeyError as exc:
            raise ReaderError("所選圖片表已不存在，請重新掃描資料來源。") from exc
        selected = route.archive + "::" + entry.name
        notes = [*route.notes, _PREVIEW_NOTE, _ANCHOR_NOTE]
        images: dict[tuple[str, str], ImgImage] = {}
        image = self._open_image(state, route.archive, entry, images)
        if image.frame_count > 50_000:
            return Clip(PurePosixPath(entry.name).name, (), notes=tuple(notes + ["圖片表超過 50,000 張，本次未載入任何幀，也未截短來源。"]),
                        source_paths=(str(archive.path) + "::" + entry.name,), timing_source="preview_only",
                        sequence_source="image_sheet", variants=variants, selected_variant=selected)
        group = state.character_groups.get(character)
        avatar_layers = None
        if group and route.archive == group.skin_archive:
            avatar_layers, outfit_notes = self._avatar_layers(state, character, image,
                str(archive.path) + "::" + entry.name, images, progress, outfit)
            notes.extend(outfit_notes)
        sources = tuple(str(archive.path) + "::" + e.name for e in (entry,))
        for key in images:
            path = str(state.files[key[0]]) + "::" + key[1]
            if path not in sources:
                sources += (path,)
        kind = "body" if group and route.archive == group.skin_archive else _kind(entry.name)
        if "_effect_" in route.archive:
            kind = "effects"
        source_map = {id(item): str(state.files[key[0]]) + "::" + item.name for key, item in images.items()}
        plans = []
        for index in range(image.frame_count):
            specs = (self._avatar_specs(avatar_layers, index, notes) if avatar_layers is not None else
                     (_LayerSpec(image, index, 0, 0, "身體" if kind == "body" else "效果貼圖", kind, source_map[id(image)]),))
            plans.append((None, index, specs, index))
        budget_note = self._budget_note(plans)
        if budget_note:
            notes.append(budget_note)
            frames = ()
        else:
            frames, decode_notes = self._decode(plans, self._anchor(image), progress)
            notes.extend(decode_notes)
        for item in images.values():
            item.clear_cache()
        notes.append(f"來源圖片表共有 {image.frame_count} 張圖片；此處沒有推導技能循環、攻擊判定或實際角色裝備。")
        body_id = selected if group and route.archive == group.skin_archive else ""
        for frame in frames:
            frame.body_sheet_id = body_id
        return Clip(PurePosixPath(entry.name).name, frames, None, tuple(dict.fromkeys(notes)), sources,
                    "preview_only", self.preview_frame_ms, "image_sheet", variants, selected,
                    body_sheet_id=body_id)

    def _pose_table(self, character: str, table_id: str, progress: Progress = None) -> PoseTable:
        tables = self.pose_library(character, progress)
        if not table_id:
            if not tables:
                raise ReaderError("這個角色尚未找到可核實的身體圖片表。")
            state = self._ready_state(character)
            group = self._character_group(state, character)
            entry = self._default_entry(self._archive(state, group.skin_archive))
            table_id = group.skin_archive + "::" + entry.name
        table = next((table for table in tables if table.id.casefold() == str(table_id).casefold()), None)
        if table is None:
            wardrobe = self.wardrobe(character, progress)
            skin = next((slot for slot in wardrobe.slots if slot.id == "skin"), None)
            item = next((item for item in skin.items if len(item.entry_names) == 1
                         and (item.archive_id + "::" + item.entry_names[0]).casefold() == str(table_id).casefold()), None) if skin else None
            if item is not None:
                state = self._ready_state(character)
                images = {}
                try:
                    image = self._open_image(state, item.archive_id, item.entry_names[0], images)
                    table = PoseTable(item.archive_id + "::" + item.entry_names[0], PurePosixPath(item.entry_names[0]).name,
                        image.frame_count, item.archive_id, item.entry_names[0], item.source_paths, True,
                        ("此表取自目前角色時裝皮膚的實際來源，原始索引與時長語義不變。",))
                    with self._lock:
                        existing = state.pose_tables.get(character, ())
                        if not any(value.id == table.id for value in existing):
                            state.pose_tables[character] = existing + (table,)
                finally:
                    for image in images.values():
                        image.clear_cache()
        if table is None:
            raise ReaderError("所選身體圖片表不屬於目前角色；未猜測跨角色或跨表索引。")
        if table.frame_count <= 0:
            raise ReaderError("這份身體圖片表的格式尚未能讀取。")
        return table

    def effective_pose_table(self, character_id: str, outfit=None, progress: Progress = None) -> PoseTable:
        """Return the actual table selected by wardrobe skin, regardless of visibility.

        No index is selected or remapped here. A missing/ambiguous selected skin
        is an error, including a missing disabled skin retained in saved state.
        A null skin item means the source's actual default body table.
        """
        choices = self._outfit_choices(character_id, outfit, progress)
        item_id = choices.get("skin", {}).get("item_id")
        if item_id is None:
            return self._pose_table(character_id, "", progress)
        wardrobe = self.wardrobe(character_id, progress)
        skin = next((slot for slot in wardrobe.slots if slot.id == "skin"), None)
        item = next((item for item in skin.items if item.id == item_id), None) if skin else None
        if item is None or len(item.entry_names) != 1:
            raise ReaderError("所選皮膚沒有唯一、可讀取的來源圖片表，未改用預設皮膚或其他表。")
        return self._pose_table(character_id, item.archive_id + "::" + item.entry_names[0], progress)

    def _canonical_body_table(self, state: _State, character: str, source: str) -> str:
        group = self._character_group(state, character)
        if group is None or "::" not in source:
            return ""
        archive, entry = source.split("::", 1)
        entry = entry.split("#IMG", 1)[0]
        archive_id = Path(archive).name.casefold()
        prefix = group.skin_archive[:-len("skin.npk")]
        if not archive_id.startswith(prefix) or archive_id not in state.files or "/avatar/skin/" not in entry.casefold():
            return ""
        try:
            actual = self._archive(state, archive_id).entry(entry)
        except (ReaderError, KeyError):
            return ""
        return archive_id + "::" + actual.name

    def load_pose(self, character_id: str, body_sheet_id: str, image_index: int,
                  progress: Progress = None, *, outfit=None, apply_outfit=True, keep_hair=False) -> Clip:
        """Read a single actual pose slice; it is never a local authored action."""
        follow_skin = outfit is not None or not apply_outfit or keep_hair
        outfit = self._pose_outfit(character_id, outfit, apply_outfit, keep_hair, progress)
        if body_sheet_id:
            self._pose_table(character_id, body_sheet_id, progress)
        if follow_skin:
            body_sheet_id = self.effective_pose_table(character_id, outfit, progress).id
        definition = {"label": "圖片索引 " + str(image_index), "body_sheet_id": body_sheet_id,
                      "frames": [{"image_index": image_index, "duration_ms": 100}]}
        clip = self.build_custom_clip(character_id, definition, progress, outfit=outfit, follow_skin=False)
        for frame in clip.frames:
            frame.duration_ms = None
            frame.local_segment_index = None
        return replace(clip, duration_ms=None, timing_source="preview_only", sequence_source="image_slice",
                       notes=tuple(note for note in clip.notes if "本機自建" not in note) +
                             ("這是單張原始姿勢切片，原始動作順序與時長未知。",))

    def build_custom_clip(self, character_id: str, definition: dict,
                          progress: Progress = None, *, outfit=None, follow_skin=True, source_clip=None) -> Clip:
        """Materialize local body-index spans without altering any source clip."""
        state = self._ready_state(character_id)
        if not isinstance(definition, dict) or not isinstance(definition.get("frames", []), (list, tuple)):
            raise ReaderError("本機動作的姿勢片段資料不完整。")
        if any(isinstance(row, dict) and isinstance(row.get("provenance"), dict)
               and (row["provenance"].get("render_mode") == "source_samples" or
                    isinstance(row["provenance"].get("source_ref"), dict) and
                    row["provenance"]["source_ref"].get("layer_filter") == "character") for row in definition.get("frames", ())):
            return self._build_referenced_local_clip(character_id, definition, progress, outfit=outfit, source_clip=source_clip)
        if type(follow_skin) is not bool:
            raise ReaderError("套用皮膚來源選項必須是開啟或關閉。")
        if outfit is not None:
            outfit = self._outfit_choices(character_id, outfit, progress)
        rows = definition.get("frames", [])
        if len(rows) > 100_000:
            raise ReaderError("本機動作超過 100,000 個片段上限。")
        images, opened, sources, plans, frame_tables = {}, {}, [], [], []
        notes = list(definition.get("notes", ()))
        notes.append("這是本機自建的姿勢索引與使用者毫秒時長；不會改動原始圖片、錄製取樣或其未知來源時長。")
        default_table = definition.get("body_sheet_id", "")
        effective = self.effective_pose_table(character_id, outfit, progress) if follow_skin and outfit is not None else None
        anchor = None
        for number, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ReaderError("本機動作的姿勢片段資料不完整。")
            duration = row.get("duration_ms")
            index = row.get("image_index")
            if isinstance(duration, bool) or not isinstance(duration, int) or not 0 <= duration <= 86_400_000:
                raise ReaderError("姿勢持續時間必須是 0 至 86,400,000 毫秒的整數。")
            if index is None:
                plans.append((duration, number, (), None))
                frame_tables.append(effective.id if effective is not None else str(row.get("body_sheet_id", default_table) or ""))
                continue
            if isinstance(index, bool) or not isinstance(index, int):
                raise ReaderError("圖片索引必須是整數，或明確的空段。")
            table = self._pose_table(character_id, str(row.get("body_sheet_id") or default_table), progress)
            if effective is not None:
                table = effective
            if not 0 <= index < table.frame_count:
                raise ReaderError(f"{table.label} 的圖片索引範圍是 0–{table.frame_count - 1}，沒有索引 {index}。")
            if table.id not in opened:
                body = self._open_image(state, table.archive_id, table.entry_name, images)
                if anchor is None:
                    anchor = self._anchor(body)
                layers, outfit_notes = self._avatar_layers(state, character_id, body, table.source_paths[0], images, progress, outfit)
                notes.extend(outfit_notes)
                opened[table.id] = layers
            plans.append((duration, number, self._avatar_specs(opened[table.id], index, notes), index))
            frame_tables.append(table.id)
        for key, image in images.items():
            sources.append(str(state.files[key[0]]) + "::" + image.name)
        budget = self._budget_note(plans)
        if budget:
            frames = ()
            notes.append(budget)
        else:
            frames, decode_notes = self._decode(plans, anchor or (0, 0), progress)
            notes.extend(decode_notes)
        for image in images.values():
            image.clear_cache()
        for local_index, (frame, table) in enumerate(zip(frames, frame_tables)):
            frame.body_sheet_id = table
            frame.local_segment_index = local_index
        unique = {table for table in frame_tables if table}
        result = Clip(str(definition.get("label", "本機動作")), frames,
                    sum(row[0] for row in plans) if frames else (0 if not plans else None),
                    tuple(dict.fromkeys(notes)), tuple(dict.fromkeys(sources)), "authored", self.preview_frame_ms,
                    "local_action", body_sheet_id=next(iter(unique)) if len(unique) == 1 else "",
                    can_override_outfit=bool(frames and unique), outfit_status="pose_index_overlay",
                    outfit_supported_slots=tuple(slot.id for slot in self.wardrobe(character_id, progress).slots))
        self._attach_local_segments(result, definition)
        return result

    @staticmethod
    def _attach_local_segments(clip, definition):
        from .action_projects import _segment_from_dict
        rows = definition.get("frames", ())
        if rows and all(isinstance(row, dict) and isinstance(row.get("provenance"), dict) for row in rows):
            try:
                clip._local_action_segments = tuple(_segment_from_dict(row["provenance"]) for row in rows)
            except ValueError as exc:
                raise ReaderError("本機片段的來源參照格式不完整。") from exc

    @staticmethod
    def _local_sample_schedule(duration, source_frames, fallback):
        weights = [frame.duration_ms if frame.duration_ms is not None else
                   frame.preview_duration_ms if frame.preview_duration_ms is not None else fallback for frame in source_frames]
        total = sum(weights)
        if not total:
            weights, total = [1] * len(source_frames), len(source_frames)
        result, accumulated, previous = [], 0, 0
        for weight in weights:
            accumulated += weight
            endpoint = duration * accumulated // total
            result.append(endpoint - previous)
            previous = endpoint
        return tuple(result)

    def _build_referenced_local_clip(self, character_id, definition, progress=None, *, outfit=None, source_clip=None):
        """Rebuild saved character-only source samples without image baking."""
        from .action_projects import _segment_from_dict, _validate_segment, character_layers
        state = self._ready_state(character_id)
        rows = definition.get("frames", ())
        if len(rows) > 100_000:
            raise ReaderError("本機動作超過100,000個片段。")
        parsed, groups, output = {}, {}, {}
        pose_rows, pose_positions = [], []
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ReaderError("本機片段資料不完整。")
            if not isinstance(row.get("provenance"), dict) or row["provenance"].get("render_mode") != "source_samples":
                pose_rows.append(row)
                pose_positions.append(index)
                continue
            try:
                segment = _segment_from_dict(row["provenance"])
                _validate_segment(segment, character_id)
            except ValueError as exc:
                raise ReaderError("角色來源片段資料不完整：" + str(exc)) from exc
            if row.get("duration_ms") != segment.duration_ms:
                raise ReaderError("角色來源片段的本機時長與保存參照不一致。")
            reference = segment.source_ref
            if reference.source_key and reference.source_key != self._source_key(state.root):
                raise ReaderError("這個角色片段屬於其他資料來源；原本機定義仍保留。")
            parsed[index] = segment
            # Single-pose sources have their own actual index/table, rather
            # than pretending source sample zero is raw sheet index zero.
            pose_identity = (segment.body_sheet_id, segment.source_image_index) if segment.source_sequence_source == "image_slice" else ()
            groups.setdefault((reference, pose_identity), []).append(index)
        if len(groups) > 16:
            raise ReaderError("單一本機動作最多重建16組不同的角色來源／衣裝參照。")
        notes = list(definition.get("notes", ()))
        sources, viewports, capabilities = [], set(), []
        skill_source_cache_keys = set()
        retained_images, raw_bytes, encoded_bytes = set(), 0, 0
        def budget_layers(frames):
            nonlocal raw_bytes, encoded_bytes
            for frame in frames:
                for layer in frame.layers:
                    if layer.image is None or id(layer.image) in retained_images:
                        continue
                    retained_images.add(id(layer.image))
                    if hasattr(layer.image, "read_bytes"):
                        continue  # Pinned runtime raster, not retained RGBA/PNG RAM.
                    elif isinstance(layer.image, (bytes, bytearray, memoryview)):
                        encoded_bytes += len(layer.image)
                    else:
                        size = layer.image_size or layer.image.size
                        raw_bytes += size[0] * size[1] * 4
            if raw_bytes > self.max_clip_bytes or encoded_bytes > self.max_replay_encoded_bytes:
                raise ReaderError("角色片段保留的共用裁片超過本機預覽記憶體預算；定義仍保留，沒有截短來源。")
        reusable_clip = source_clip
        for (reference, pose_identity), positions in groups.items():
            _progress(progress, "重建角色來源：" + reference.action_id)
            saved_outfit = json.loads(reference.outfit_json) if reference.outfit_json else None
            context = getattr(reusable_clip, "_recording_context", None)
            wanted = reference.variant_id or reference.action_id
            retained_key = getattr(reusable_clip, "_skill_cache_key", None)
            same_source = bool(context and context.get("state") is state and context.get("character") == character_id
                and (reusable_clip.selected_variant == wanted or reusable_clip.selected_variant.startswith(wanted + "::"))
                and (retained_key is None or self._skill_cache_key_is_current(retained_key)))
            captured_outfit = getattr(reusable_clip, "_render_outfit_json", "")
            same_outfit = ((not captured_outfit and saved_outfit is None) or bool(captured_outfit and saved_outfit is not None
                and json.loads(captured_outfit) == self._outfit_choices(character_id, saved_outfit, progress)))
            if same_source and same_outfit:
                source_clip = reusable_clip
            elif pose_identity:
                if pose_identity[1] is None:
                    raise ReaderError("單張角色來源缺少原圖片索引，未猜測其他姿勢。")
                source_clip = self.load_pose(character_id, pose_identity[0], pose_identity[1], progress,
                                             outfit=saved_outfit, apply_outfit=True)
            else:
                action_id = reference.variant_id or reference.action_id
                source_clip = self.load_clip(character_id, reference.job_id, action_id, progress, outfit=saved_outfit)
            if not source_clip.frames:
                raise ReaderError("角色片段的原來源目前無法重建；保留本機參照，沒有改用其他圖片表。")
            cache_identity = getattr(source_clip, "_skill_cache_key", None)
            if cache_identity is not None:
                skill_source_cache_keys.add(cache_identity)
            skill_source_cache_keys.update(getattr(source_clip, "_skill_source_cache_keys", ()))
            capabilities.append(source_clip.can_override_outfit)
            if source_clip.source_viewport:
                viewports.add(source_clip.source_viewport)
            notes.extend(source_clip.notes)
            for position in positions:
                segment = parsed[position]
                sources.extend(segment.source_paths)
                first, last = segment.source_first_sample, segment.source_last_sample
                if last >= len(source_clip.frames):
                    raise ReaderError("來源取樣範圍已不存在，未截短或替換已保存片段。")
                selected = source_clip.frames[first:last + 1]
                actual = tuple((frame.source_index, frame.source_tick, frame.duration_ms, frame.preview_duration_ms) for frame in selected)
                expected = tuple(zip(segment.source_indices, segment.source_ticks, segment.source_durations_ms, segment.source_preview_durations_ms))
                if actual != expected:
                    raise ReaderError("來源取樣索引／刻度／原生或預覽時間已改變；未把本機片段套到另一段來源。")
                schedule = self._local_sample_schedule(segment.duration_ms, selected, source_clip.preview_frame_ms)
                frames = tuple(replace(frame, duration_ms=duration, layers=character_layers(frame, reference),
                                       local_segment_index=position) for frame, duration in zip(selected, schedule))
                budget_layers(frames)
                output[position] = frames
            del source_clip
        if pose_rows:
            pose_groups = {}
            for position, row in zip(pose_positions, pose_rows):
                provenance = row.get("provenance", {})
                reference = None
                if isinstance(provenance, dict) and isinstance(provenance.get("source_ref"), dict) and provenance["source_ref"].get("layer_filter") == "character":
                    segment = _segment_from_dict(provenance)
                    _validate_segment(segment, character_id)
                    reference = segment.source_ref
                pose_groups.setdefault(reference, []).append((position, row))
            if len(pose_groups) > 16:
                raise ReaderError("本機動作最多使用16組不同的保存姿勢衣裝／篩選參照。")
            for reference, items in pose_groups.items():
                stripped = [{key: value for key, value in row.items() if key != "provenance"} for position, row in items]
                pose_definition = dict(definition, frames=stripped)
                saved_outfit = json.loads(reference.outfit_json) if reference and reference.outfit_json else outfit
                if reference and reference.source_key and reference.source_key != self._source_key(state.root):
                    raise ReaderError("保存姿勢片段屬於其他資料來源。")
                pose_clip = self.build_custom_clip(character_id, pose_definition, progress, outfit=saved_outfit)
                if len(pose_clip.frames) != len(items):
                    raise ReaderError("本機姿勢片段無法完整重建；未截短混合動作。")
                for (position, row), frame in zip(items, pose_clip.frames):
                    output[position] = (replace(frame, local_segment_index=position,
                        layers=character_layers(frame, reference) if reference else frame.layers),)
                budget_layers(tuple(frame for values in output.values() for frame in values))
                sources.extend(pose_clip.source_paths)
                notes.extend(pose_clip.notes)
                capabilities.append(pose_clip.can_override_outfit)
        frames = tuple(frame for index in range(len(rows)) for frame in output.get(index, ()))
        notes.append("本機角色來源片段保留來源樣本、P+O、RGBA／縮放與圖層順序，依保存衣裝及軌道篩選重建；FX／場景／介面未複製。當前持續時間是本機排程，原始未知／原生／預覽時間另存於參照。")
        unique_tables = {frame.body_sheet_id for frame in frames if frame.body_sheet_id}
        result = Clip(str(definition.get("label", "本機角色動作")), frames,
            sum(row["duration_ms"] for row in rows), tuple(dict.fromkeys(notes)), tuple(dict.fromkeys(sources)),
            "authored", self.preview_frame_ms, "local_action",
            source_viewport=next(iter(viewports)) if len(viewports) == 1 else None,
            body_sheet_id=next(iter(unique_tables)) if len(unique_tables) == 1 else "",
            can_override_outfit=bool(capabilities and all(capabilities)), outfit_status="saved_reference_outfit")
        self._attach_local_segments(result, definition)
        result._skill_source_cache_keys = tuple(skill_source_cache_keys)
        return result

    def _find_image(self, state: _State, path: str, character: str,
                    images: dict[tuple[str, str], ImgImage], progress: Progress) -> tuple[ImgImage, str] | None:
        from .pvf import normalize_path
        try:
            path = normalize_path(path)
        except ValueError:
            return None
        paths = [path] + (["sprite/" + path] if not path.startswith("sprite/") else [])
        candidates = []
        for image_path in paths:
            parts = image_path.split("/")[:-1]
            for end in range(len(parts), 1, -1):
                archive_id = "_".join(parts[:end]) + ".npk"
                if archive_id in state.files:
                    candidates.append(archive_id)
        if state.public_catalog is not None:
            for image_path in paths:
                candidates.extend(name.casefold() for name in state.public_catalog.image_package_candidates(image_path)
                                  if name.casefold() in state.files)
        group = state.character_groups.get(character)
        family = group.family if group else _key(character.split("/")[-1].split(".")[0])
        related = [name for name in state.files if "_" + family + "_" in name] if family else []
        # Exact path-derived packages come first. A bounded fallback covers older
        # packages with different grouping; it never indexes all 14,000 archives.
        folder = PurePosixPath(path).parent.name
        related.sort(key=lambda name: (folder not in name, "_skin.npk" not in name, name))
        if len(state.files) <= 32:
            related.extend(state.files)
        for archive_id in list(dict.fromkeys(candidates + related))[:64]:
            _progress(progress, f"定位來源貼圖：{PurePosixPath(path).name}")
            archive = self._archive(state, archive_id)
            for candidate in paths:
                try:
                    entry = archive.entry(candidate)
                except KeyError:
                    continue
                return self._open_image(state, archive_id, entry, images), str(archive.path) + "::" + entry.name
            if "/" not in path:
                matches = [entry for entry in archive.entries if PurePosixPath(entry.name).name.casefold() == path]
                if len(matches) == 1:
                    entry = matches[0]
                    return self._open_image(state, archive_id, entry, images), str(archive.path) + "::" + entry.name
        return None

    def _animation_clip(self, state: _State, route: _Route, selected_path: str | None,
                        character: str, progress: Progress, outfit=None) -> Clip:
        direct = getattr(route.script_skill, "animation_paths", ())
        indirect = set(getattr(route.script_skill, "referenced_animation_paths", ())) - set(direct)
        variants = tuple(Choice(route.id + "::" + path, ("ACT/OBJ 獨立 ANI · " if path in indirect else "ANI · ") + path,
            "animation_reference" if path in indirect else "animation", "local_animation_reference" if path in indirect else "source_reference")
            for path in route.animation_paths)
        if route.reference_only and selected_path is None:
            return Clip(route.label, (), notes=route.notes + ("請明確選擇一份 ANI 以獨立檢視；ACT/OBJ 分支未執行，也未串成技能序列。",),
                source_paths=route.source_paths, timing_source="preview_only", sequence_source="local_animation_references", variants=variants)
        animation_path = selected_path or (route.animation_paths[0] if route.animation_paths else "")
        if animation_path not in route.animation_paths or state.catalog is None:
            return Clip(route.label, (), notes=route.notes + ("這份來源沒有可核實的 ANI 動畫參照，未產生猜測序列。",),
                        timing_source="preview_only", variants=variants)
        _progress(progress, "讀取來源動畫的圖片索引與幀延遲…")
        try:
            animation = state.catalog.animation(animation_path)
        except (OSError, ValueError, KeyError):
            return Clip(route.label, (), notes=route.notes + ("來源動畫含有尚未支援或不完整的語法，未建立猜測幀。",),
                        source_paths=route.source_paths + (animation_path,), timing_source="preview_only",
                        variants=variants, selected_variant=route.id + "::" + animation_path)
        notes = [*route.notes, _ANCHOR_NOTE]
        if animation_path in indirect:
            notes.append("目前僅檢視 ACT/OBJ 明示引用的這一份 ANI，使用該 ANI 自身幀與延遲；未套用 ACT 控制、分支順序或偏移。")
        if len(route.animation_paths) > 1:
            notes.append("此技能有多個明確動畫參照，請分別切換檢視；這些參照不會被串成猜測的技能順序。")
        if animation.attachments:
            notes.append("來源另有 ALS 圖層事件；目前未模擬事件同步、添加／移除動畫或遊戲狀態機。")
        if animation.warnings:
            notes.append("來源動畫有未解析或缺少的屬性，僅顯示已讀出的幀與貼圖。")
        images: dict[tuple[str, str], ImgImage] = {}
        resolved = {}
        missing = set()
        sources = list(route.source_paths) + [animation_path]
        plans, frame_tables = [], []
        avatar_tables = {}
        anchor = None
        transformations = False
        for position, source_frame in enumerate(animation.frames):
            if position % 8 == 0:
                _progress(progress, f"核對來源動畫幀 {position + 1}/{len(animation.frames)}…")
            specs = []
            body_tables = set()
            transformations |= (source_frame.scale_x != 1 or source_frame.scale_y != 1 or source_frame.rotation != 0
                                or source_frame.rgba != (255, 255, 255, 255) or source_frame.flip_type != 0
                                or source_frame.graphic_effect != 0 or "clip" in source_frame.properties)
            for layer in sorted(source_frame.layers, key=lambda layer: layer.z):
                if layer.image_path not in resolved:
                    try:
                        resolved[layer.image_path] = self._find_image(state, layer.image_path, character, images, progress)
                    except (ReaderError, KeyError):
                        resolved[layer.image_path] = None
                resource = resolved[layer.image_path]
                if resource is None:
                    missing.add(layer.image_path)
                    continue
                image, source = resource
                if source not in sources:
                    sources.append(source)
                if not 0 <= layer.image_index < image.frame_count:
                    missing.add(f"{layer.image_path}（索引 {layer.image_index}）")
                    continue
                if anchor is None:
                    info = image.frame_info(layer.image_index)
                    anchor = info.canvas_width // 2, info.canvas_height // 2
                body_table = self._canonical_body_table(state, character, source)
                if body_table:
                    body_tables.add(body_table)
                if body_table and outfit is not None:
                    if body_table not in avatar_tables:
                        avatar_tables[body_table], outfit_notes = self._avatar_layers(state, character, image, source, images, progress, outfit)
                        notes.extend(outfit_notes)
                    specs.extend(replace(spec, x=layer.x, y=layer.y)
                                 for spec in self._avatar_specs(avatar_tables[body_table], layer.image_index, notes))
                    continue
                if outfit is not None and _kind(layer.image_path) == "clothes":
                    continue
                specs.append(_LayerSpec(image, layer.image_index, layer.x, layer.y,
                                        PurePosixPath(layer.image_path).name, _kind(layer.image_path), source))
            duration = source_frame.duration_ms
            if duration is not None and duration < 0:
                duration = None
            plans.append((duration, source_frame.number, tuple(specs), source_frame.image_index))
            frame_tables.append(next(iter(body_tables)) if len(body_tables) == 1 else "")
        if transformations:
            notes.append("來源含縮放、旋轉、顏色、翻轉、裁切或混合效果；目前未套用這些變形，畫面只顯示原始貼圖與來源位移，不能視為完整遊戲重播。")
        if missing:
            notes.append(f"有 {len(missing)} 份貼圖或索引尚未找到，已保留原動畫幀位置與延遲，缺圖不會被移除：" + "、".join(sorted(missing)[:4]))
        budget_note = self._budget_note(plans)
        if budget_note:
            notes.append(budget_note)
            frames = ()
        else:
            frames, decode_notes = self._decode(plans, anchor or (0, 0), progress)
            notes.extend(decode_notes)
        for image in images.values():
            image.clear_cache()
        for frame, table in zip(frames, frame_tables):
            frame.body_sheet_id = table
        for key, image in images.items():
            source = str(state.files[key[0]]) + "::" + image.name
            if source not in sources:
                sources.append(source)
        timing_verified = bool(frames) and all(frame.duration_ms is not None for frame in frames)
        if not timing_verified:
            notes.append("來源未提供所有可用幀延遲，完整動作時長未知；缺少延遲的幀使用標示的預覽節奏。")
        duration = sum(frame.duration_ms for frame in frames) if timing_verified else None
        unique = {table for table in frame_tables if table}
        return Clip(route.label, frames, duration, tuple(dict.fromkeys(notes)), tuple(dict.fromkeys(sources)),
                    "source" if timing_verified else "preview_only", self.preview_frame_ms,
                    "animation_script", variants, route.id + "::" + animation_path,
                    body_sheet_id=next(iter(unique)) if len(unique) == 1 else "")

    def _skill_options(self, state: _State, route: _Route):
        public, skill = state.public_catalog, route.public_skill
        if public is None or skill is None:
            return (), {}, {}
        recordings = {"rep:" + item.relative_path: item for item in public.replay_candidates(skill, route.public_owner)}
        packages = {}
        for item in public.resource_candidates(skill):
            compatible, reason = public.candidate_compatible(item, route.public_owner)
            key = item.npk.casefold()
            if compatible and key in state.files:
                packages[key] = item, reason
        choices = []
        for key, item in recordings.items():
            try:
                probe = state.replay_probes.get(self._probe_key(item))
            except OSError:
                probe = None
            choices.append(Choice(route.id + "::" + key, "客戶端錄製 · " + Path(item.relative_path).name, "recording",
                "playable_recording" if probe and probe["supported"] else "recording_unsupported" if probe else "recording_pending",
                not probe or probe["supported"], probe["error"] if probe else "選取時驗證原始錄製格式與來源圖層。"))
        choices.extend(Choice(route.id + "::package:" + key, "待核實獨立圖表 · " + item[0].npk, "image_candidate", "image_candidate")
                       for key, item in packages.items())
        return tuple(choices), recordings, packages

    def _public_skill_clip(self, state: _State, route: _Route, selected: str | None,
                           character: str, progress: Progress) -> Clip:
        choices, recordings, packages = self._skill_options(state, route)
        if selected is None and recordings:
            selected = next((key for key, reference in recordings.items()
                             if self._probe_recording(state, reference, progress)["supported"]), next(iter(recordings)))
            choices, recordings, packages = self._skill_options(state, route)
        selected = selected or (next(iter(recordings)) if recordings else
                                "package:" + next(iter(packages)) if packages else "")
        if selected.startswith("rep:") and selected in recordings:
            reference = recordings[selected]
            return self._replay_clip(state, route, reference, choices, route.id + "::" + selected, character, progress)
        archive_id, image_name = "", None
        if selected.startswith("package:"):
            archive_id = selected[len("package:"):]
        elif selected.startswith("image:") and "::" in selected:
            archive_id, image_name = selected[len("image:"):].split("::", 1)
        if archive_id in packages:
            candidate, compatibility = packages[archive_id]
            temp_route = _Route(route.id, character, route.label, "sheet", archive_id)
            clip = self._sheet_clip(state, temp_route, image_name, character, progress)
            image_choices = tuple(Choice(route.id + "::image:" + archive_id + "::" + choice.id.split("::", 1)[1],
                                         "待核實圖表 · " + choice.label, "image_candidate", "image_candidate") for choice in clip.variants)
            entry = clip.selected_variant.split("::", 1)[1]
            return replace(clip, label=route.label + " · 待核實獨立圖表",
                notes=("這只是名稱候選圖片包的獨立圖表，未核實為此技能的實際調用，沒有合成角色或猜測技能幀順序。",
                       compatibility, "候選證據：" + candidate.evidence + " / " + candidate.relation_type + "；" + candidate.detail)
                      + clip.notes + route.notes,
                source_paths=route.source_paths + clip.source_paths, sequence_source="candidate_image_sheet",
                variants=choices + image_choices, selected_variant=route.id + "::image:" + archive_id + "::" + entry)
        description = state.public_catalog.source_description(route.public_skill) if state.public_catalog and route.public_skill else ""
        notes = ("這個技能目前沒有通過角色身份篩選的錄製或圖片候選，未建立猜測動畫。",) + route.notes
        if description:
            notes += ("公開頁面原文：\n" + description,)
        return Clip(route.label, (), notes=notes, source_paths=route.source_paths,
                    timing_source="preview_only", sequence_source="metadata_only", variants=choices)

    def _replay_clip(self, state: _State, route: _Route, reference, variants, selected: str,
                     character: str, progress: Progress) -> Clip:
        from .skill_replay import ReplayFormatError, load_replay
        _progress(progress, "驗證客戶端錄製的校驗值、幀與圖片引用…")
        notes = ["這是客戶端自帶 SkillReplay 的錄製繪圖順序，不是從 NPK 圖片排列猜測，也不是重建完整 PVF 技能狀態機。",
                 "錄製刻度單位尚未獨立核實；播放僅假設 1 tick = 1 ms 作預覽，duration_ms 保持未知，並非原始姿勢延遲。",
                 "可核對唯一角色、姿勢索引與來源畫布時，衣櫃可作暫時顯示替換；原始錄製、武器／轉職飾件、FX及場景圖層保留。未核對部件回退原錄製外觀。",
                 "來源關聯：" + reference.evidence]
        try:
            replay = self._read_replay(reference.path, progress)
        except (OSError, ReplayFormatError) as exc:
            return Clip(route.label + " · 錄製尚未支援", (), notes=tuple(notes + ["此錄製檔未通過目前格式校驗，沒有產生部分或猜測幀；可改選其他錄製或待核實獨立圖表。"])
                        + ("原始格式診斷：" + type(exc).__name__ + ": " + str(exc),) + route.notes, source_paths=(reference.path,) + route.source_paths,
                        timing_source="replay_preview", sequence_source="client_replay", variants=variants, selected_variant=selected)
        with self._replay_assembly_reservation(replay):
            if state.public_catalog is not None:
                _progress(progress, "批次定位本錄製引用的 IMG 圖片包…")
                state.public_catalog.prime_image_packages(replay.strings)
            from .job_variants import replay_profile
            profile = {}
            recording_digest = ""
            if (character, reference.relative_path.casefold()) in {
                    ("public:Female Mage", "mage/bellatrix.rep"), ("public:Male Priest", "priest/awakening.rep"),
                    ("public:Male Priest", "priest/metamorphosis.rep"), ("public:Female Priest", "atpriest/depravitysevensins.rep"),
                    ("public:Male Priest", "priest/haptism.rep")}:
                with Path(reference.path).open("rb") as handle:
                    recording_digest = hashlib.file_digest(handle, "sha256").hexdigest()
                    profile = replay_profile(character, reference.relative_path, recording_digest)
            if profile:
                notes.extend(profile["evidence"])
            images, resolved, missing = {}, {}, set()
            body_geometry = {}
            plans = []
            source_keys = set()
            source_specs = {}
            estimated, atlas_peak = 0, 0
            single_decode_peak = 0
            rotations, special_states, special_blends = set(), set(), set()
            sources = list(dict.fromkeys((reference.path, *route.source_paths)))
            for number, recorded in enumerate(replay.frames):
                if number % 16 == 0:
                    _progress(progress, f"定位錄製幀 {number + 1}/{len(replay.frames)} 的實際貼圖…")
                specs = []
                for source in recorded.layers:
                    if source.image_path not in resolved:
                        try:
                            resolved[source.image_path] = self._find_image(state, source.image_path, character, images, progress)
                        except (ReaderError, KeyError):
                            resolved[source.image_path] = None
                    resource = resolved[source.image_path]
                    if resource is None:
                        missing.add(source.image_path)
                        continue
                    image, path = resource
                    if path not in sources:
                        sources.append(path)
                    if not 0 <= source.image_index < image.frame_count:
                        missing.add(source.image_path + "#" + str(source.image_index))
                        continue
                    info = image.frame_info(source.image_index)
                    if source.role == "body" and "/avatar/skin/" in source.image_path.casefold():
                        body_geometry[source.image_path, source.image_index] = (info.canvas_width, info.canvas_height, image.frame_count)
                    if not all(math.isfinite(value) for value in (source.origin_x, source.origin_y, source.scale_x, source.scale_y)):
                        raise ReaderError("錄製含有無效的圖片變形數值，未建立猜測圖層。")
                    transform_key = (source.scale_x, source.scale_y, info.x - source.origin_x,
                                     info.y - source.origin_y, source.rgba, source.rotation, source.blend)
                    source_key = id(image), source.image_index
                    if source_key not in source_keys:
                        source_keys.add(source_key)
                        estimated += info.width * info.height * 4
                        image_atlas_peak = max((s.width * s.height * 4 for s in image.sprites), default=0)
                        atlas_peak = max(atlas_peak, image_atlas_peak)
                        single_decode_peak = max(single_decode_peak, info.width * info.height * 4 + image_atlas_peak)
                        source_specs[source_key] = image, source.image_index
                    if source.rotation:
                        rotations.add(source.rotation)
                    if source.state_pushes or source.shader or any(source.flags):
                        special_states.add(source.command_id)
                    special_blends.add(source.blend)
                    specs.append((image, source, path, transform_key))
                plans.append((recorded, tuple(specs)))
            budget = estimated + atlas_peak
            encoded_mode = budget > self.max_clip_bytes
            single_limit = min(self.max_clip_bytes, 64 * 1024 * 1024)
            if encoded_mode and single_decode_peak > single_limit:
                for image in images.values():
                    image.clear_cache()
                notes.append(f"單張來源圖與其圖集的解碼峰值約 {single_decode_peak / 1024 / 1024:.1f} MiB，超過 {single_limit / 1024 / 1024:g} MiB 上限；未載入任何幀、未截短錄製。")
                return Clip(route.label + " · 客戶端錄製", (), notes=tuple(notes), source_paths=tuple(sources),
                            timing_source="replay_preview", sequence_source="client_replay", variants=variants, selected_variant=selected)
            raw_pixels, encoded_pixels, pixel_sizes, encoded_bytes, encoded_mode, disk_mode, limit_note = self._prepare_replay_pixels(source_specs, encoded_mode, progress)
            render_states = {}
            if limit_note:
                return Clip(route.label + " · 客戶端錄製", (), notes=tuple(notes) + (limit_note,), source_paths=tuple(sources),
                    timing_source="replay_preview", sequence_source="client_replay", variants=variants, selected_variant=selected)
            frames, decode_errors, decoded_sources = [], 0, []
            composition_hints = {}
            geometry_hints = {}
            from .render_hints import reviewed_preview_composition, reviewed_preview_geometry
            for number, (recorded, specs) in enumerate(plans):
                if number % 16 == 0:
                    _progress(progress, f"繪製客戶端錄製 {number + 1}/{len(plans)}…")
                layers = []
                source_layers = {}
                primary_body = set()
                for image, source, path, key in specs:
                    try:
                        base_key = id(image), source.image_index
                        if encoded_mode:
                            pixels = encoded_pixels.get(base_key)
                            if pixels is None:
                                decode_errors += 1
                                continue
                            size = pixel_sizes[base_key]
                        else:
                            if base_key not in raw_pixels:
                                raw_pixels[base_key] = self._read_source_frame(image, source.image_index)
                            pixels = raw_pixels[base_key].image
                            size = pixels.size
                        if key not in render_states:
                            render_states[key] = RenderTransform(*key)
                        hint_pixels = _LazyRasterPixels(self, pixels) if hasattr(pixels, "read_bytes") or isinstance(pixels, (bytes, bytearray, memoryview)) else pixels
                        if base_key not in composition_hints:
                            composition_hints[base_key] = reviewed_preview_composition(source.image_path, source.image_index, hint_pixels)
                        geometry_key = base_key, source.blend, source.rotation, source.origin_x, source.origin_y, key[2], key[3]
                        if geometry_key not in geometry_hints:
                            geometry_hints[geometry_key] = reviewed_preview_geometry(source.image_path, source.image_index, hint_pixels,
                                raw_mode=source.blend, rotation=source.rotation, origin=(source.origin_x, source.origin_y), offset=key[2:4],
                                recording=reference.relative_path, recording_sha256=recording_digest)
                        # P is the source canvas top-left and O its local transform
                        # pivot. Translate to P+O, then scale crop-O. At identity the
                        # result is exactly P+crop; actor and attached FX agree.
                        screen_x, screen_y = source.x + source.origin_x, source.y + source.origin_y
                        attributes = {"tick": recorded.tick, "command_id": source.command_id,
                                      "draw_opcode": getattr(source, "draw_opcode", 3),
                                      "recorded_xy": [source.x, source.y], "origin": [source.origin_x, source.origin_y],
                                      "screen_pivot": [screen_x, screen_y],
                                      "scale": [source.scale_x, source.scale_y], "rotation_raw": source.rotation,
                                      "rgba": source.rgba, "blend": source.blend, "state_pushes": source.state_pushes,
                                      "shader_hex": source.shader.hex(), "flags": source.flags}
                        render_role = profile.get("render_roles", {}).get(source.image_path,
                            "body" if source.image_path == profile.get("body_path") else source.role)
                        if render_role != source.role:
                            attributes["original_source_role"] = source.role
                            attributes["reviewed_render_role"] = render_role
                            attributes["render_role_profile"] = profile.get("profile_id", "Bellatrix-exact-sha256-v06")
                        extension = getattr(source, "source_payload", b"")[39:]
                        if extension:
                            attributes["image_extension_hex"] = extension.hex()
                        if not layers:
                            attributes["frame_clip_events"] = recorded.clip_events
                            attributes["frame_command_ids"] = recorded.command_ids
                        provenance = path + f"#IMG{source.image_index};REP=" + reference.relative_path + ";" + json.dumps(attributes, separators=(",", ":"))
                        layers.append(Layer(PurePosixPath(source.image_path).name, pixels, screen_x, screen_y,
                                            render_role, provenance, render_states[key], size, composition_hints[base_key], geometry_hints[geometry_key]))
                        source_layers[id(source)] = layers[-1]
                        if source.role == "body" and source.rgba == (255, 255, 255, 255) and source.scale_x and source.scale_y and not source.rotation:
                            state_transform = render_states[key]
                            xs = (screen_x + state_transform.offset_x * source.scale_x,
                                  screen_x + (state_transform.offset_x + size[0]) * source.scale_x)
                            ys = (screen_y + state_transform.offset_y * source.scale_y,
                                  screen_y + (state_transform.offset_y + size[1]) * source.scale_y)
                            visible = not replay.viewport or (max(xs) > replay.viewport[0] and min(xs) < replay.viewport[2]
                                and max(ys) > replay.viewport[1] and min(ys) < replay.viewport[3])
                            if visible:
                                primary_body.add((source.image_path, source.image_index,
                                                  self._canonical_body_table(state, character, path),
                                                  source.x, source.y, source.origin_x, source.origin_y))
                    except (OSError, ImgError, IndexError):
                        decode_errors += 1
                # Source ticks and preview display intervals are deliberately separate
                # from the still-unknown native millisecond / ANI DELAY field.
                main_index = next(iter(primary_body))[1] if len(primary_body) == 1 else None
                body_table = next(iter(primary_body))[2] if len(primary_body) == 1 else ""
                frames.append(Frame(None, number, tuple(layers), main_index,
                                    recorded.tick, recorded.duration_ticks, body_table))
                decoded_sources.append(source_layers)
            for image in images.values():
                image.clear_cache()
            notes.append(f"保留完整 {len(frames)} 個錄製取樣；tick {replay.frames[0].tick}–{replay.frames[-1].tick}，header duration={replay.duration_ticks} ticks；共同使用錄製畫面座標與各 IMG 的來源 pivot。")
            if disk_mode:
                notes.append(f"共用無損貼圖約 {encoded_bytes / 1024 / 1024:.1f} MiB，使用有容量上限的本機暫存快取以配合所有視窗的共享記憶體目標；保留完整取樣與原始畫布，顯示時按需解碼。")
            elif encoded_mode:
                notes.append(f"原始裁片總量約 {estimated / 1024 / 1024:.1f} MiB，改為共用無損 PNG 記憶體資料 {encoded_bytes / 1024 / 1024:.1f} MiB（壓縮資料上限 {self.max_replay_encoded_bytes / 1024 / 1024:g} MiB）；單張解碼峰值約 {single_decode_peak / 1024 / 1024:.1f} MiB（上限 {single_limit / 1024 / 1024:g} MiB）。顯示層只解碼當前幀並使用有限快取，不建立整份 RGBA 或放大圖片。")
            else:
                notes.append(f"共用原始 RGBA 貼圖約 {estimated / 1024 / 1024:.1f} MiB；縮放與透明度只在顯示當前幀時套用，不預先生成巨大的變形圖片。")
            if rotations:
                notes.append("錄製含旋轉值，但其角度單位尚未核實，未猜測套用；raw rotation 保留於各圖層來源。")
            if special_states or special_blends != {0} or replay.unknown_commands:
                notes.append(f"錄製的部分 shader／狀態堆疊／翻轉旗標／混合碼 {sorted(special_blends)} 與 {len(replay.unknown_commands)} 類非圖片命令尚未完整模擬；原始 RGBA 像素與混合欄位保留，可於檢視器切換預覽混合方式，並非已還原原生 shader／混合效果或逐像素等同客戶端。原值及命令索引保留供查核。")
            if missing or decode_errors:
                notes.append(f"有 {len(missing)} 份圖片引用未找到、{decode_errors} 個圖層解碼失敗；來源幀位置仍完整保留，這份回放含缺圖。" + "、".join(sorted(missing)[:4]))
            if replay.viewport:
                notes.append(f"共用顯示外框使用來源最常用的原點 clip 矩形 {replay.viewport}；保留完整離屏圖層，並非已重現每個 draw 當下的裁切狀態。")
            notes.extend(route.notes)
            unique = {frame.body_sheet_id for frame in frames if frame.body_sheet_id}
            result = Clip(route.label + " · 客戶端錄製", tuple(frames), None, tuple(notes), tuple(sources),
                        "replay_preview", self.preview_frame_ms, "client_replay", variants, selected, replay.viewport,
                        next(iter(unique)) if len(unique) == 1 else "", initial_sample_index=profile.get("initial_sample_index", 0))
            from .replay_outfit import AVATAR_SLOTS, plan_overlay
            wardrobe = self.wardrobe(character, progress)
            skin_paths = {name for slot in wardrobe.slots if slot.id == "skin" for item in slot.items for name in item.entry_names}
            recorded_bodies = {draw.image_path for frame in replay.frames for draw in frame.layers
                               if draw.role == "body" and "/avatar/skin/" in draw.image_path.casefold()}
            reason = profile.get("outfit_disabled", "")
            if not reason and (len(recorded_bodies) != 1 or not recorded_bodies.issubset(skin_paths)):
                reason = "錄製身體未能唯一對應目前角色的已索引皮膚來源；保留原錄製外觀。來源：" + ("、".join(sorted(recorded_bodies)) or "沒有 avatar/skin draw")
            body_path = next(iter(recorded_bodies), "")
            probe = plan_overlay(replay, body_path.rsplit("/", 1)[0] + "/", disabled_reason=reason)
            result.can_override_outfit = probe.supported
            result.outfit_status = "recorded_outfit" if probe.supported else "unsupported_recording"
            result.outfit_supported_slots = tuple(slot.id for slot in wardrobe.slots if slot.id in AVATAR_SLOTS) if probe.supported else ()
            result.outfit_diagnostics = probe.diagnostics
            if probe.diagnostics:
                result.notes += probe.diagnostics
            result._recording_context = {"state": state, "character": character, "replay": replay,
                "decoded": tuple(decoded_sources), "geometry": body_geometry, "body_path": body_path,
                "reference": reference, "profile": profile,
                "source_sha256": recording_digest,
                "resources": {name: Path(resource[1].split("::", 1)[0]).name.casefold() for name, resource in resolved.items() if resource}}
            return result

    def apply_recording_outfit(self, character_id: str, clip: Clip, outfit, progress: Progress = None) -> Clip:
        """Apply a bounded temporary avatar overlay to an already decoded REP.

        Retained source draws reuse their exact Layer objects. The immutable raw
        replay and decoded baseline are shared by retained source/derived clips.
        Additional selected crops have their own max_clip_bytes
        budget, so repeated wardrobe choices do not accumulate old overlays.
        """
        from .replay_outfit import AVATAR_SLOTS, OverlayComponent, plan_overlay
        state = self._ready_state(character_id)
        origin = getattr(clip, "_recording_origin", clip)
        context = getattr(origin, "_recording_context", None)
        if not context or context["state"] is not state or context["character"] != character_id:
            raise ReaderError("這份錄製預覽不屬於目前角色／來源；請重新載入後再換裝。")
        if not origin.can_override_outfit:
            return origin
        choices = self._outfit_choices(character_id, outfit, progress)
        wardrobe = self.wardrobe(character_id, progress)
        components, enabled = [], []
        for slot in wardrobe.slots:
            if slot.id not in AVATAR_SLOTS or not choices[slot.id]["enabled"]:
                continue
            enabled.append(slot.id)
            item_id = choices[slot.id]["item_id"]
            if slot.id == "skin" and item_id is None:
                path = context["body_path"]
                components.append(OverlayComponent("skin", path, context["resources"].get(path, "")))
            elif item_id is not None:
                item = next(item for item in slot.items if item.id == item_id)
                components.extend(OverlayComponent(slot.id, name, item.archive_id, item.id) for name in item.entry_names)
        images, validated, resources = {}, {}, {}
        decoded_ids = {key for mapping in context["decoded"] for key in mapping}
        pairing_cache, pairing_proofs, pairing_errors = {}, {}, {}
        def match_avatar(draw, body):
            from .avatar_frames import native_frame_equivalence
            key = draw.image_path, draw.image_index, body.image_index
            if key in pairing_cache:
                return pairing_cache[key]
            result = False
            if id(draw) in decoded_ids and id(body) in decoded_ids:
                archive_id = context["resources"].get(draw.image_path, "")
                try:
                    geometry = context["geometry"].get((body.image_path, body.image_index))
                    image = self._open_image(state, archive_id, draw.image_path, images)
                    if geometry is not None and image.frame_count == geometry[2] and 0 <= body.image_index < image.frame_count:
                        info = image.frame_info(draw.image_index)
                        if (info.canvas_width, info.canvas_height) == geometry[:2]:
                            archive = self._archive(state, archive_id)
                            entry = archive.entry(draw.image_path)
                            reservation = self._resource_budget.try_reserve(256 * 1024, purpose="native avatar held-frame proof") if self._resource_budget is not None else nullcontext()
                            if reservation is None:
                                raise ReaderError("共享記憶體目標暫無原服裝索引核對空間；目前畫面保留。")
                            with reservation:
                                method = native_frame_equivalence(image, draw.image_index, body.image_index,
                                    lambda offset, length: archive.read_range(entry, offset, length))
                            if method:
                                result = True
                                resources[archive_id, draw.image_path, draw.image_index] = image, info
                                pairing_proofs[key] = {"source_archive": archive_id, "source_entry": entry.name,
                                    "recorded_index": draw.image_index, "body_pose_index": body.image_index, "method": method}
                except ReaderError:
                    raise
                except (OSError, ImgError, NpkError, KeyError, IndexError, ValueError) as exc:
                    pairing_errors[key] = f"原服裝 {draw.image_path}#{draw.image_index} 的同姿勢來源尚未核對：{exc}"
            pairing_cache[key] = result
            return result
        def validate(component, body):
            key = component.archive_id, component.image_path, body.image_path, body.image_index
            if key in validated:
                return validated[key]
            if id(body) not in decoded_ids:
                result = False, f"身體 {body.image_path}#{body.image_index} 未成功解碼，保留原取樣。"
            else:
                try:
                    geometry = context["geometry"].get((body.image_path, body.image_index))
                    image = self._open_image(state, component.archive_id, component.image_path, images)
                    if geometry is None or image.frame_count != geometry[2] or not 0 <= body.image_index < image.frame_count:
                        raise ReaderError(f"{component.image_path} 圖片數 {image.frame_count} 與原身體 {geometry[2] if geometry else '未知'} 不符，未挪用索引 {body.image_index}。")
                    info = image.frame_info(body.image_index)
                    if (info.canvas_width, info.canvas_height) != geometry[:2]:
                        raise ReaderError(f"{component.image_path}#{body.image_index} 畫布 {(info.canvas_width, info.canvas_height)} 與原身體 {geometry[:2]} 不符，未猜測對齊。")
                    resources[component.archive_id, component.image_path, body.image_index] = image, info
                    result = not self._offcanvas_avatar_placeholder(image, info), ""
                except (OSError, ReaderError, ImgError, NpkError, KeyError, IndexError) as exc:
                    result = False, f"部件 {component.slot}／{component.image_path}#{body.image_index}：{exc}"
            validated[key] = result
            return result
        try:
            plan = plan_overlay(context["replay"], context["body_path"].rsplit("/", 1)[0] + "/",
                components=components, enabled_slots=enabled, apply=True, validate=validate, progress=progress,
                match_avatar=match_avatar)
            selected_specs = {}
            def retained(sample, draw):
                old = context["decoded"][sample].get(id(draw.source))
                if not draw.archive_id:
                    return old
                prefix = str(state.files.get(draw.archive_id, "")) + "::" + draw.source.image_path + f"#IMG{draw.source.image_index};"
                return old if old is not None and old.source.startswith(prefix) else None
            for sample, draws in enumerate(plan.frames):
                for draw in draws:
                    if not draw.archive_id or retained(sample, draw) is not None:
                        continue
                    key = draw.archive_id, draw.source.image_path, draw.source.image_index
                    selected_specs[key] = resources[key]
            estimated = sum(info.width * info.height * 4 for image, info in selected_specs.values())
            atlas_peak = max((sprite.width * sprite.height * 4 for image, info in selected_specs.values() for sprite in image.sprites), default=0)
            if estimated + atlas_peak > self.max_clip_bytes:
                diagnostic = f"所選換裝裁片約 {(estimated + atlas_peak) / 1024 / 1024:.1f} MiB，超過額外換裝 {self.max_clip_bytes / 1024 / 1024:g} MiB 預算；完整保留原錄製外觀。"
                result = replace(origin, outfit_status="recorded_outfit_fallback",
                                 outfit_diagnostics=origin.outfit_diagnostics + (diagnostic,), notes=origin.notes + (diagnostic,))
            else:
                pixels, decode_diagnostics, failed_keys = {}, [], set()
                staged_raw, staged_png, staged_sizes, _, staged_encoded, staged_disk, _ = self._prepare_replay_pixels(
                    {key: (image, key[2]) for key, (image, info) in selected_specs.items()}, False, progress)
                for number, (key, (image, info)) in enumerate(selected_specs.items()):
                    if number % 16 == 0:
                        _progress(progress, f"讀取相同來源索引的換裝裁片 {number + 1}/{len(selected_specs)}…")
                    try:
                        if staged_encoded:
                            payload = staged_png.get(key)
                            if payload is None:
                                raise ImgError("所選來源裁片未成功解碼。")
                            pixels[key] = payload, info.x, info.y, staged_sizes[key]
                        else:
                            decoded = staged_raw.get(key) or self._read_source_frame(image, key[2])
                            pixels[key] = decoded.image, decoded.x, decoded.y, decoded.image.size
                    except ReaderError:
                        raise
                    except (OSError, ImgError, IndexError, ValueError) as exc:
                        failed_keys.add(key)
                        decode_diagnostics.append(f"所選部件 {key[1]}#{key[2]} 解碼失敗：{exc}；對應完整取樣保留原外觀。")
                    finally:
                        image.clear_cache()
                frames = []
                new_sources = []
                uncovered_samples = set(plan.uncovered_samples)
                for sample, draws in enumerate(plan.frames):
                    if any((draw.archive_id, draw.source.image_path, draw.source.image_index) in failed_keys for draw in draws if draw.archive_id):
                        uncovered_samples.add(sample)
                        frames.append(origin.frames[sample])
                        continue
                    layers = []
                    for draw in draws:
                        original = retained(sample, draw)
                        if original is not None:
                            layers.append(original)
                            continue
                        if not draw.archive_id:
                            continue  # Preserve the baseline's already reported missing draw.
                        source = draw.source
                        key = draw.archive_id, source.image_path, source.image_index
                        payload, crop_x, crop_y, size = pixels[key]
                        path = str(state.files[draw.archive_id]) + "::" + source.image_path
                        new_sources.append(path)
                        attributes = {"kind": "temporary_avatar_render_overlay", "slot": draw.slot,
                            "sample": sample, "source_tick": context["replay"].frames[sample].tick,
                            "anchor_rep": context["reference"].relative_path, "anchor_command": source.command_id,
                            "original_paths": draw.original_paths, "original_body_path": context["body_path"],
                            "recorded_xy": [source.x, source.y], "origin": [source.origin_x, source.origin_y],
                            "screen_pivot": [source.x + source.origin_x, source.y + source.origin_y],
                            "scale": [source.scale_x, source.scale_y], "rgba": source.rgba,
                            "rotation_raw": source.rotation, "blend": source.blend,
                            "state_pushes": source.state_pushes, "shader_hex": source.shader.hex(), "flags": source.flags}
                        native_pairs = [proof for proof in pairing_proofs.values() if proof["source_entry"] in draw.original_paths
                                        and proof["body_pose_index"] == source.image_index]
                        if native_pairs:
                            attributes["original_component_index_proofs"] = native_pairs
                        transform = RenderTransform(source.scale_x, source.scale_y, crop_x - source.origin_x,
                            crop_y - source.origin_y, source.rgba, source.rotation, source.blend)
                        provenance = path + f"#IMG{source.image_index};RENDER_OVERLAY=" + json.dumps(attributes, separators=(",", ":"))
                        layers.append(Layer(PurePosixPath(source.image_path).name, payload,
                            source.x + source.origin_x, source.y + source.origin_y,
                            "body" if draw.slot == "skin" else "clothes", provenance, transform, size))
                    frame = replace(origin.frames[sample], layers=tuple(layers))
                    # The source pose index/tick stays original; only a selected
                    # same-pose skin's actual source-table reference may change.
                    skin_component = next((item for item in components if item.slot == "skin"), None)
                    if sample in plan.applied_samples and frame.body_sheet_id and skin_component:
                        frame.body_sheet_id = skin_component.archive_id + "::" + skin_component.image_path
                    frames.append(frame)
                diagnostics = plan.diagnostics + tuple(pairing_errors.values())[:4] + tuple(decode_diagnostics[:8])
                if pairing_proofs:
                    diagnostics += (f"原錄製有 {len(pairing_proofs)} 組服裝保留索引；已核對其原生連結或完全相同的來源資料，只配對唯一且變形一致的身體，未改寫原索引。",)
                if uncovered_samples:
                    diagnostics += ("保留原外觀的取樣索引：" + ", ".join(map(str, sorted(uncovered_samples))),)
                note = ("衣櫃僅作暫時 avatar 顯示替換；完整保留來源取樣／刻度／姿勢索引／P+O pivot／朝向縮放，"
                        "原 FX、場景、武器與轉職飾件沿用同一來源圖層及順序。額外裁片只用於預覽與有上限的暫存快取，不寫回來源或存入動作定義。")
                if staged_disk:
                    note += " 本次額外裁片使用暫存快取，以配合所有視窗的共享記憶體目標。"
                unique = {frame.body_sheet_id for frame in frames if frame.body_sheet_id}
                result = replace(origin, frames=tuple(frames),
                    body_sheet_id=next(iter(unique)) if len(unique) == 1 else "",
                    source_paths=tuple(dict.fromkeys((*origin.source_paths, *new_sources))),
                    outfit_status="partial_overlay" if uncovered_samples else "render_overlay",
                    outfit_diagnostics=diagnostics,
                    notes=tuple(value for value in origin.notes if value not in origin.outfit_diagnostics) + (note,) + diagnostics)
            result._recording_origin = origin
            result._recording_context = context
            result._outfit_coverage = {"total_samples": len(origin.frames),
                "applied_samples": tuple(sample for sample in plan.applied_samples if sample not in uncovered_samples) if result.outfit_status in ("partial_overlay", "render_overlay") else (),
                "uncovered_samples": tuple(sorted(uncovered_samples)) if result.outfit_status in ("partial_overlay", "render_overlay") else tuple(range(len(origin.frames))),
                "native_component_pair_proofs": tuple(pairing_proofs.values())}
            result._render_outfit_json = (json.dumps(choices, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if result.outfit_status in ("render_overlay", "partial_overlay") else "")
            return result
        finally:
            for image in images.values():
                image.clear_cache()

    def load_clip(self, character_id: str, job_id: str, action_id: str, progress: Progress = None, *, outfit=None) -> Clip:
        with self._lock:
            state = self._state
        if state is None:
            raise ReaderError("請先選擇遊戲資料夾並掃描資源。")
        selected = None
        route = state.routes.get(action_id)
        if route is None and "::" in action_id:
            root_id, selected = action_id.split("::", 1)
            if root_id in state.files:
                route = state.routes.get("npk:" + root_id)
            else:
                route = state.routes.get(root_id)
        if route is None or route.character != character_id:
            raise ReaderError("這個動作或圖片表不屬於目前選擇的角色，請重新選取。")
        if job_id:
            if state.job_characters.get(job_id) != character_id:
                raise ReaderError("這個職業不屬於目前選擇的角色。")
            if route.kind == "public_skill" and route.id not in {action.id for action in (
                    *state.actions_by_job.get(job_id, ()), *state.shared_basic_actions.get(character_id, ()),
                    *state.actions_by_job.get(character_id + "|" + route.public_owner, ()))}:
                raise ReaderError("這個技能不在目前職業的來源技能清單，未跨職業自動套用。")
            selected_action = next((action for action in state.actions_by_job.get(job_id, ()) if action.id == route.id), None)
            if selected_action and selected_action.playback_status == "profile_source_unverified":
                return Clip(route.label, (), notes=(selected_action.detail,), source_paths=route.source_paths,
                            timing_source="preview_only", sequence_source="unsupported_profile_source")
        cache_key = self._skill_cache_identity(state, character_id, job_id, action_id, outfit=outfit)
        if cache_key is not None:
            cached = self.get_cached_skill_clip(cache_key)
            if cached is not None:
                _progress(progress, f"載入完成：{len(cached.frames)} 幀")
                return cached
        # Explicit local-action outfits may share an immutable cached replay
        # baseline. The source-skill UI supplies None for its recorded look.
        result = None
        if cache_key is not None and outfit is not None and route.kind in ("public_skill", "client_recording"):
            baseline = self.load_clip(character_id, job_id, action_id, progress, outfit=None)
            if baseline.sequence_source == "client_replay":
                result = copy(baseline)
        try:
            if result is not None:
                pass
            elif route.kind == "sheet":
                result = self._sheet_clip(state, route, selected, character_id, progress, outfit)
            elif route.kind == "basic_demo":
                result = self._basic_demo_clip(state, route, character_id, progress, outfit)
            elif route.kind == "basic_placeholder":
                result = Clip(route.label, (), notes=route.notes, source_paths=route.source_paths,
                              timing_source="preview_only", sequence_source="deferred_by_user")
            elif route.kind == "public_skill":
                result = self._public_skill_clip(state, route, selected, character_id, progress)
            elif route.kind == "client_recording":
                result = self._replay_clip(state, route, route.replay_reference,
                    (Choice(route.id, Path(route.replay_reference.path).name),), route.id, character_id, progress)
            else:
                result = self._animation_clip(state, route, selected, character_id, progress, outfit)
        except (OSError, NpkError, ImgError, IndexError) as exc:
            raise ReaderError("這份資源含有不完整或尚未支援的圖片資料，未建立猜測幀；請選擇其他圖片表。") from exc
        if result.sequence_source == "client_replay" and outfit is not None and result.can_override_outfit:
            result = self.apply_recording_outfit(character_id, result, outfit, progress)
        elif result.sequence_source in ("image_sheet", "animation_script") and result.frames and any(frame.body_sheet_id for frame in result.frames):
            result.can_override_outfit = True
            result.outfit_status = "pose_index_overlay"
            result.outfit_supported_slots = tuple(slot.id for slot in self.wardrobe(character_id, progress).slots)
        from .job_variants import profile_for_job, PROFILE_PREVIEW_PAGES
        selected_profile = profile_for_job(job_id)
        if selected_profile and selected_profile["fact_id"] in PROFILE_PREVIEW_PAGES and result.sequence_source == "client_replay":
            if not getattr(result, "_recording_context", {}).get("profile"):
                return Clip(route.label, (), notes=("目前錄製摘要與此變身的已核對來源不符；未套用舊角色分類或其他姿勢。",),
                            source_paths=result.source_paths, timing_source="preview_only", sequence_source="unsupported_profile_source")
        _progress(progress, f"載入完成：{len(result.frames)} 幀")
        if cache_key is not None and result.frames:
            # Discover actual resource dependencies before creating the final
            # key. Default/explicit variant requests alias one canonical owner.
            canonical_action = result.selected_variant or action_id
            canonical_key = self._skill_cache_identity(state, character_id, job_id, canonical_action,
                                                       outfit=outfit, clip=result)
            request_key = self._skill_cache_identity(state, character_id, job_id, action_id, outfit=outfit, clip=result)
            canonical_key = canonical_key or request_key
            with self._lock:
                if self._state is not state:
                    raise ReaderError("資料來源已切換，已停止先前技能的載入。")
                if canonical_key is not None:
                    result._skill_cache_key = canonical_key
                    result = self._skill_cache.put(canonical_key, result,
                        aliases=(request_key,) if request_key is not None else ())
        return result


# Both names are intentionally available for app bootstraps.
ResourceService = ReaderService
DFOService = ReaderService
