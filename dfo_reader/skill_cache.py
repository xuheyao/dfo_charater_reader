"""Bounded, Qt-independent retention of recently viewed skill clips.

Eviction drops this cache's references only. It never closes shared images,
unpins another owner, or mutates source frames, so displayed/local derivatives
continue to own their raster references independently.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock
import time

DEFAULT_IDLE_SECONDS = 20 * 60
DEFAULT_MAX_ENTRIES = 64
DEFAULT_MAX_BYTES = 5 * 1024 ** 3


def clip_retained_bytes(clip):
    """Conservative raster/structure estimate; measured admission stays primary."""
    images, clips, replays = set(), set(), set()
    total, pending = 0, [clip]
    while pending:
        current = pending.pop()
        if current is None or id(current) in clips:
            continue
        clips.add(id(current))
        frames = getattr(current, "frames", ())
        total += 512 + len(frames) * 192
        for frame in frames:
            total += len(frame.layers) * 256
            for layer in frame.layers:
                source = layer.image
                if source is None or id(source) in images:
                    continue
                images.add(id(source))
                if hasattr(source, "read_bytes"):
                    total += 256  # Disk bytes remain in the independent PNG pool.
                elif isinstance(source, (bytes, bytearray, memoryview)):
                    total += len(source)
                else:
                    size = layer.image_size or getattr(source, "size", (0, 0))
                    total += size[0] * size[1] * 4
        origin = getattr(current, "_recording_origin", None)
        if origin is not None:
            pending.append(origin)
        context = getattr(current, "_recording_context", None)
        if context:
            replay = context.get("replay")
            if replay and id(replay) not in replays:
                replays.add(id(replay))
                total += len(replay.frames) * 256
                total += sum(512 + len(getattr(layer, "source_payload", b""))
                             for frame in replay.frames for layer in frame.layers)
    return total


@dataclass
class _Entry:
    clip: object
    retained_bytes: int
    last_viewed: float
    inactive_since: float | None


class SkillClipCache:
    def __init__(self, *, idle_seconds=DEFAULT_IDLE_SECONDS, max_entries=DEFAULT_MAX_ENTRIES,
                 max_bytes=DEFAULT_MAX_BYTES, clock=None):
        if idle_seconds <= 0 or max_entries <= 0 or max_bytes <= 0:
            raise ValueError("skill cache bounds must be positive")
        self.idle_seconds = float(idle_seconds)
        self.max_entries, self.max_bytes = int(max_entries), int(max_bytes)
        self._clock = clock or time.monotonic
        self._entries = OrderedDict()
        self._aliases = {}
        self._active = set()
        self._bytes = 0
        self._lock = RLock()
        self._evictions = {"idle": 0, "pressure": 0, "bound": 0}

    def _drop(self, key, reason):
        entry = self._entries.pop(key)
        self._bytes -= entry.retained_bytes
        self._aliases = {alias: target for alias, target in self._aliases.items() if target != key}
        self._evictions[reason] += 1

    def _expire(self, now):
        keys = [key for key, entry in self._entries.items() if key not in self._active
                and entry.inactive_since is not None and now - entry.inactive_since >= self.idle_seconds]
        for key in keys:
            self._drop(key, "idle")
        return len(keys)

    def _trim(self):
        while len(self._entries) > self.max_entries or self._bytes > self.max_bytes:
            key = next((key for key in self._entries if key not in self._active), None)
            if key is None:
                break
            self._drop(key, "bound")

    def get(self, key):
        with self._lock:
            now = self._clock()
            self._expire(now)
            key = self._aliases.get(key, key)
            entry = self._entries.get(key)
            if entry is None:
                return None
            entry.last_viewed = now
            if key not in self._active:
                entry.inactive_since = now
            self._entries.move_to_end(key)
            return entry.clip

    def put(self, key, clip, *, aliases=()):
        """One canonical owner, including when two workers return the same key."""
        with self._lock:
            now = self._clock()
            self._expire(now)
            existing = self._entries.get(key)
            if existing is not None:
                clip = existing.clip
                existing.last_viewed = now
                if key not in self._active:
                    existing.inactive_since = now
                self._entries.move_to_end(key)
            else:
                entry = _Entry(clip, clip_retained_bytes(clip), now, None if key in self._active else now)
                self._entries[key] = entry
                self._bytes += entry.retained_bytes
            for alias in aliases:
                if alias != key:
                    self._aliases[alias] = key
            self._trim()
            return clip

    def set_active_keys(self, keys):
        with self._lock:
            now = self._clock()
            active = {self._aliases.get(key, key) for key in keys}
            for key in self._active - active:
                entry = self._entries.get(key)
                if entry is not None:
                    entry.inactive_since = entry.last_viewed = now
                    self._entries.move_to_end(key)
            for key in active:
                entry = self._entries.get(key)
                if entry is not None:
                    entry.inactive_since = None
                    entry.last_viewed = now
                    self._entries.move_to_end(key)
            self._active = active
            self._expire(now)
            self._trim()

    def expire(self):
        with self._lock:
            return self._expire(self._clock())

    def set_max_bytes(self, value):
        if value <= 0:
            raise ValueError("skill cache byte bound must be positive")
        with self._lock:
            self.max_bytes = int(value)
            self._trim()

    def evict_one(self):
        """Release the least recently viewed inactive entry, then remeasure."""
        with self._lock:
            expired = self._expire(self._clock())
            key = next((key for key in self._entries if key not in self._active), None)
            if key is None:
                return bool(expired)
            self._drop(key, "pressure")
            return True

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._aliases.clear()
            self._active.clear()
            self._bytes = 0

    def status(self):
        with self._lock:
            return {"entries": len(self._entries), "retained_bytes_estimate": self._bytes,
                    "active_entries": sum(key in self._active for key in self._entries),
                    "idle_seconds": self.idle_seconds, "max_entries": self.max_entries,
                    "max_retained_bytes": self.max_bytes, "evictions": dict(self._evictions)}
