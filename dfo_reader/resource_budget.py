"""Cooperative memory admission and bounded private render cache.

The target covers measured private bytes of registered updated processes plus
outstanding preallocation estimates. It is not an OS-enforced RAM limit.
Callers reserve conservative peak space BEFORE allocating; active clips and Qt
allocations are included in the next process measurement, not just cache sizes.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from threading import RLock, local
import time
import uuid
import weakref

DEFAULT_MEMORY_BUDGET = 5 * 1024 ** 3
DEFAULT_DISK_BUDGET = 10 * 1024 ** 3
MAX_CACHE_ENTRIES = 65536
MAX_PNG_BYTES = 64 * 1024 ** 2
MAX_IMAGE_BYTES = 64 * 1024 ** 2
STARTUP_HEADROOM = 128 * 1024 ** 2
_UNSET = object()
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class ResourceBudgetError(OSError):
    pass


class BudgetExceeded(ResourceBudgetError):
    def __init__(self, message="共享記憶體目標不足。請關閉其他 DFO Reader 視窗或提高共享目標後再試；目前畫面會保留。"):
        super().__init__(message)


class DiskCacheFull(ResourceBudgetError):
    pass


class InstanceAlreadyRunning(ResourceBudgetError):
    pass


def _process_observation(pid):
    """Read process identity and memory; never changes another process."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ("peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged",
                                                   "nonpaged", "pagefile", "peak_pagefile", "private")]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        handle = kernel.OpenProcess(0x0400 | 0x0010, False, int(pid))
        if not handle:
            error = ctypes.get_last_error()
            return {"alive": error not in (87, 1168), "start_id": None, "private_bytes": None, "working_set_bytes": None,
                    "measurement_kind": "private_commit"}
        try:
            created, exited, user, system = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(user), ctypes.byref(system)):
                raise ResourceBudgetError("無法核對 Reader 程序身份。")
            alive = not (exited.dwHighDateTime or exited.dwLowDateTime)
            start = str((created.dwHighDateTime << 32) | created.dwLowDateTime)
            counters = Counters(); counters.cb = ctypes.sizeof(counters)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
            return {"alive": alive, "start_id": start, "private_bytes": int(counters.private) if ok else None,
                    "working_set_bytes": int(counters.ws) if ok else None, "measurement_kind": "private_commit"}
        finally:
            kernel.CloseHandle(handle)
    folder = Path("/proc") / str(pid)
    try:
        stat = (folder / "stat").read_text()
        fields = stat[stat.rfind(")") + 2:].split()
        status = (folder / "status").read_text()
        rss = int(re.search(r"^VmRSS:\s*(\d+)", status, re.M).group(1)) * 1024
        try:
            rollup = (folder / "smaps_rollup").read_text()
            private = sum(int(n) for n in re.findall(r"^Private_(?:Clean|Dirty|Hugetlb):\s*(\d+)", rollup, re.M)) * 1024
            kind = "private_resident"
        except OSError:
            private, kind = rss, "working_set_estimate"
        return {"alive": True, "start_id": fields[19], "private_bytes": private,
                "working_set_bytes": rss, "measurement_kind": kind}
    except FileNotFoundError:
        return {"alive": False, "start_id": None, "private_bytes": None, "working_set_bytes": None,
                "measurement_kind": "unavailable"}
    except (OSError, ValueError, AttributeError, IndexError):
        return {"alive": True, "start_id": None, "private_bytes": None, "working_set_bytes": None,
                "measurement_kind": "unavailable"}


def _positive(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= 2 ** 50:
        raise ValueError(name + " must be a positive byte count")
    return value


@dataclass(frozen=True)
class DiskImageRef:
    path: str
    sha256: str
    byte_length: int
    image_size: tuple[int, int]
    alpha_bounds: tuple[int, int, int, int] | None

    @property
    def size(self):
        return self.image_size

    def read_bytes(self):
        if not _DIGEST.fullmatch(self.sha256) or not 0 < self.byte_length <= MAX_PNG_BYTES:
            raise ResourceBudgetError("暫存圖片參照不完整。")
        try:
            with Path(self.path).open("rb") as stream:
                raw = stream.read(self.byte_length + 1)
        except OSError as exc:
            raise ResourceBudgetError("暫存圖片已不可讀，請重新載入來源。") from exc
        if len(raw) != self.byte_length or hashlib.sha256(raw).hexdigest() != self.sha256:
            raise ResourceBudgetError("暫存圖片摘要／長度不符，未顯示損壞資料。")
        _check_png(raw, self.image_size)
        return raw


DiskRasterRef = DiskImageRef


def _check_png(raw, size):
    if (not isinstance(raw, bytes) or not 24 <= len(raw) <= MAX_PNG_BYTES
            or raw[:8] != b"\x89PNG\r\n\x1a\n" or len(size) != 2
            or not all(isinstance(n, int) and n > 0 for n in size)
            or size[0] * size[1] * 4 > MAX_IMAGE_BYTES
            or (int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")) != tuple(size)):
        raise ResourceBudgetError("暫存僅接受有界、尺寸相符的無損 PNG 圖片。")


class MemoryReservation:
    def __init__(self, manager, token, size):
        self._manager, self.token, self.bytes = manager, token, size
        self._closed = False

    def close(self):
        if not self._closed:
            self._closed = True
            self._manager._release_reservation(self.token)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class ResourceBudget:
    """One manager lease; same-PID managers share one observed memory charge."""
    def __init__(self, runtime_dir=None, *, process_probe=None, pid=None, startup_headroom=0):
        base = os.environ.get("DFO_READER_RUNTIME_DIR")
        default = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache")) / "DFOReader/render-cache-v1"
        self.runtime_dir = Path(runtime_dir if runtime_dir is not None else base or default).resolve()
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self._images = self.runtime_dir / "images"; self._images.mkdir(exist_ok=True)
        self._database = self.runtime_dir / "resources.sqlite3"
        self._probe = process_probe or _process_observation
        self._pid = os.getpid() if pid is None else int(pid)
        self._owner = uuid.uuid4().hex
        self._closed = False
        self._lock = RLock()
        self._handles = weakref.WeakValueDictionary()
        self._memory_reclaimers = {}
        self._reclaim_local = local()
        self._startup_reservation = None
        if isinstance(startup_headroom, bool) or not isinstance(startup_headroom, int) or startup_headroom < 0:
            raise ValueError("startup_headroom must be a nonnegative byte count")
        own = self._probe(self._pid)
        if not own.get("alive") or not own.get("start_id") or own.get("private_bytes") is None:
            raise ResourceBudgetError("無法量測目前 Reader 的私有記憶體，未啟用未受控載入。")
        self._start = str(own["start_id"])
        try:
            self._initialize()
        except sqlite3.Error as exc:
            raise ResourceBudgetError("無法開啟共享資源帳本，請使用可寫入的本機暫存資料夾。") from exc
        with self._transaction() as db:
            metrics = self._clean(db)
            policy = self._policy(db)
            if not policy["allow_multiple_instances"] and any(key != (self._pid, self._start) for key in metrics):
                raise InstanceAlreadyRunning("已有 DFO Reader 視窗。可在既有視窗啟用允許多開；不會關閉現有視窗。")
            own = self._probe(self._pid)
            if own.get("private_bytes") is None:
                raise ResourceBudgetError("目前 Reader 的記憶體量測暫時不可用；未新增視窗。")
            status = self._status(db, metrics)
            new_private = 0 if (self._pid, self._start) in metrics else int(own["private_bytes"])
            if status["measurement_incomplete"] or new_private + startup_headroom > status["available_bytes"]:
                raise BudgetExceeded("共享記憶體目標不足以新增 Reader 視窗。請關閉其他 Reader 視窗或提高共享目標；既有視窗不受影響。")
            if db.execute("SELECT COUNT(*) FROM instances").fetchone()[0] >= 1024:
                raise ResourceBudgetError("Reader 登記數量超過上限。")
            db.execute("INSERT INTO instances VALUES(?,?,?,?,?,?,0)",
                       (self._owner, self._pid, self._start, int(own["private_bytes"]), int(own.get("working_set_bytes") or 0), time.time()))
            if startup_headroom:
                token = uuid.uuid4().hex
                db.execute("INSERT INTO reservations VALUES(?,?,?,?)", (token, self._owner, startup_headroom, "Qt window startup"))
                self._startup_reservation = MemoryReservation(self, token, startup_headroom)
            self._remove_orphans(db)

    def _connect(self):
        db = sqlite3.connect(str(self._database), timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def _initialize(self):
        db = self._connect()
        try:
            try:
                db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
            db.executescript("""
                CREATE TABLE IF NOT EXISTS policy(id INTEGER PRIMARY KEY, memory_limit INTEGER NOT NULL,
                    disk_limit INTEGER NOT NULL, disk_enabled INTEGER NOT NULL, allow_multiple INTEGER NOT NULL, revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS instances(owner TEXT PRIMARY KEY,pid INTEGER NOT NULL,start TEXT NOT NULL,
                    private_bytes INTEGER NOT NULL,working_set INTEGER NOT NULL,seen REAL NOT NULL,closing INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS reservations(token TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES instances(owner) ON DELETE CASCADE,
                    bytes INTEGER NOT NULL,purpose TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS blobs(sha TEXT PRIMARY KEY,bytes INTEGER NOT NULL,width INTEGER NOT NULL,height INTEGER NOT NULL,accessed REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS pins(token TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES instances(owner) ON DELETE CASCADE,
                    sha TEXT NOT NULL REFERENCES blobs(sha) ON DELETE CASCADE);
                CREATE INDEX IF NOT EXISTS pins_sha ON pins(sha);
                CREATE TABLE IF NOT EXISTS cache_keys(key TEXT PRIMARY KEY,sha TEXT NOT NULL REFERENCES blobs(sha) ON DELETE CASCADE,accessed REAL NOT NULL);
            """)
            db.execute("INSERT OR IGNORE INTO policy VALUES(1,?,?,1,1,1)", (DEFAULT_MEMORY_BUDGET, DEFAULT_DISK_BUDGET))
            db.execute("BEGIN IMMEDIATE")
            if "alpha" not in {item[1] for item in db.execute("PRAGMA table_info(blobs)")}:
                db.execute("ALTER TABLE blobs ADD COLUMN alpha TEXT")
            db.execute("COMMIT")
        finally:
            db.close()

    @contextmanager
    def _transaction(self):
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException as exc:
            if db.in_transaction:
                db.execute("ROLLBACK")
            if isinstance(exc, sqlite3.Error):
                raise ResourceBudgetError("共享資源帳本暫時忙碌或不可讀，未新增載入；目前畫面會保留。") from exc
            raise
        finally:
            db.close()

    def _policy(self, db):
        p = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
        return {"budget_bytes": p["memory_limit"], "disk_budget_bytes": p["disk_limit"],
                "disk_cache_enabled": bool(p["disk_enabled"]), "allow_multiple_instances": bool(p["allow_multiple"]),
                "policy_revision": p["revision"]}

    def _clean(self, db):
        metrics, observations, removed = {}, {}, False
        for item in db.execute("SELECT * FROM instances").fetchall():
            pid = item["pid"]
            if pid not in observations:
                try:
                    observations[pid] = self._probe(pid)
                except OSError:
                    observations[pid] = {"alive": True}
            actual = observations[pid]
            if not actual.get("alive", True) or (actual.get("start_id") is not None and str(actual["start_id"]) != item["start"]):
                db.execute("DELETE FROM instances WHERE owner=?", (item["owner"],)); removed = True
                continue
            self._remove_closed_owner(db, item["owner"])
            if db.execute("SELECT 1 FROM instances WHERE owner=?", (item["owner"],)).fetchone() is None:
                continue
            private = int(actual.get("private_bytes") if actual.get("private_bytes") is not None else item["private_bytes"])
            working = int(actual.get("working_set_bytes") if actual.get("working_set_bytes") is not None else item["working_set"])
            db.execute("UPDATE instances SET private_bytes=?,working_set=?,seen=? WHERE owner=?", (private, working, time.time(), item["owner"]))
            metrics[(pid, item["start"])] = (private, working, actual.get("measurement_kind", "last_observed_private_bytes"),
                                             actual.get("private_bytes") is None or actual.get("start_id") is None)
        if removed:
            self._remove_orphans(db)
        return metrics

    def _remove_closed_owner(self, db, owner):
        db.execute("DELETE FROM instances WHERE owner=? AND closing=1 AND NOT EXISTS(SELECT 1 FROM pins WHERE owner=?) "
                   "AND NOT EXISTS(SELECT 1 FROM reservations WHERE owner=?)", (owner, owner, owner))

    def _file(self, digest):
        if not _DIGEST.fullmatch(digest):
            raise ResourceBudgetError("暫存索引無效。")
        return self._images / (digest + ".png")

    def _remove_orphans(self, db):
        known = {item[0] for item in db.execute("SELECT sha FROM blobs")}
        for path in self._images.iterdir():
            if path.name.endswith(".tmp") or (path.suffix == ".png" and _DIGEST.fullmatch(path.stem) and path.stem not in known):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass

    def _assert_open(self, db):
        if self._closed or db.execute("SELECT 1 FROM instances WHERE owner=?", (self._owner,)).fetchone() is None:
            raise ResourceBudgetError("Reader 資源管理已關閉。")

    def read_policy(self):
        with self._transaction() as db:
            return self._policy(db)

    def configure(self, total_bytes=None, *, allow_multiple_instances=None, disk_cache_enabled=None, disk_budget_bytes=None):
        if total_bytes is not None:
            _positive(total_bytes, "total_bytes")
        if disk_budget_bytes is not None:
            _positive(disk_budget_bytes, "disk_budget_bytes")
        with self._lock, self._transaction() as db:
            self._assert_open(db); self._clean(db)
            p = self._policy(db)
            db.execute("UPDATE policy SET memory_limit=?,disk_limit=?,disk_enabled=?,allow_multiple=?,revision=revision+1 WHERE id=1",
                (total_bytes if total_bytes is not None else p["budget_bytes"],
                 disk_budget_bytes if disk_budget_bytes is not None else p["disk_budget_bytes"],
                 int(p["disk_cache_enabled"] if disk_cache_enabled is None else bool(disk_cache_enabled)),
                 int(p["allow_multiple_instances"] if allow_multiple_instances is None else bool(allow_multiple_instances))))
            self._evict(db, 0, 0)
            return self._policy(db)

    def _status(self, db, metrics):
        policy = self._policy(db)
        private = sum(item[0] for item in metrics.values())
        working = sum(item[1] for item in metrics.values())
        reserved = db.execute("SELECT COALESCE(SUM(bytes),0) FROM reservations").fetchone()[0]
        disk, count = db.execute("SELECT COALESCE(SUM(bytes),0),COUNT(*) FROM blobs").fetchone()
        pinned = db.execute("SELECT COALESCE(SUM(bytes),0) FROM blobs WHERE EXISTS(SELECT 1 FROM pins WHERE pins.sha=blobs.sha)").fetchone()[0]
        kinds = sorted({item[2] for item in metrics.values()})
        incomplete = any(item[3] for item in metrics.values())
        return {**policy, "private_bytes": private, "working_set_bytes": working, "reserved_bytes": reserved,
                "accounted_bytes": private + reserved, "available_bytes": 0 if incomplete else max(0, policy["budget_bytes"] - private - reserved),
                "tracked_processes": len(metrics), "disk_bytes": disk, "disk_pinned_bytes": pinned, "disk_files": count,
                "over_budget": private + reserved > policy["budget_bytes"], "disk_over_budget": disk > policy["disk_budget_bytes"],
                "measurement_kind": ",".join(kinds) or ("private_commit" if os.name == "nt" else "private_resident"),
                "measurement_incomplete": incomplete, "hard_os_ram_cap": False,
                "scope": "registered_updated_instances", "untracked_instances_possible": True}

    def status(self):
        with self._lock, self._transaction() as db:
            return self._status(db, self._clean(db))

    def add_memory_reclaimer(self, callback):
        """Register a weak local cache callback; never invoked in a DB transaction.

        A callback drops one inactive retained entry and returns whether it did
        useful work. Active images and other processes are never controlled.
        """
        reference = weakref.WeakMethod(callback) if getattr(callback, "__self__", None) is not None else weakref.ref(callback)
        token = uuid.uuid4().hex
        with self._lock:
            if self._closed:
                raise ResourceBudgetError("Reader 資源管理已關閉。")
            self._memory_reclaimers[token] = reference
        return token

    def remove_memory_reclaimer(self, token):
        with self._lock:
            self._memory_reclaimers.pop(token, None)

    def _try_reserve_once(self, amount, purpose):
        with self._lock, self._transaction() as db:
            self._assert_open(db)
            status = self._status(db, self._clean(db))
            self._assert_open(db)
            if amount > status["available_bytes"]:
                return None
            if db.execute("SELECT COUNT(*) FROM reservations WHERE owner=?", (self._owner,)).fetchone()[0] >= 1024:
                raise ResourceBudgetError("同時載入的資源保留數量超過上限。")
            token = uuid.uuid4().hex
            db.execute("INSERT INTO reservations VALUES(?,?,?,?)", (token, self._owner, amount, str(purpose)[:200]))
            return MemoryReservation(self, token, amount)

    def try_reserve(self, amount, *, purpose=""):
        _positive(amount, "amount")
        result = self._try_reserve_once(amount, purpose)
        if result is not None or getattr(self._reclaim_local, "active", False):
            return result
        self._reclaim_local.active = True
        try:
            # Bounded even if another worker keeps adding cache entries. Each
            # successful drop is followed by a fresh measured admission check;
            # freed Python objects need not immediately reduce private commit.
            for _ in range(256):
                with self._lock:
                    callbacks = [(token, reference()) for token, reference in self._memory_reclaimers.items()]
                    for token, callback in callbacks:
                        if callback is None:
                            self._memory_reclaimers.pop(token, None)
                reclaimed = False
                for _, callback in callbacks:
                    if callback is None or not callback():
                        continue
                    reclaimed = True
                    result = self._try_reserve_once(amount, purpose)
                    if result is not None:
                        return result
                if not reclaimed:
                    break
            return None
        finally:
            self._reclaim_local.active = False

    def reserve_or_raise(self, amount, *, purpose=""):
        result = self.try_reserve(amount, purpose=purpose)
        if result is None:
            raise BudgetExceeded()
        return result

    def _release_reservation(self, token):
        with self._lock, self._transaction() as db:
            self._clean(db)
            db.execute("DELETE FROM reservations WHERE token=? AND owner=?", (token, self._owner))
            self._remove_closed_owner(db, self._owner)

    def _evict(self, db, incoming, new_files):
        limit = self._policy(db)["disk_budget_bytes"]
        size, count = db.execute("SELECT COALESCE(SUM(bytes),0),COUNT(*) FROM blobs").fetchone()
        candidates = db.execute("SELECT sha,bytes FROM blobs WHERE NOT EXISTS(SELECT 1 FROM pins WHERE pins.sha=blobs.sha) ORDER BY accessed,sha").fetchall()
        chosen, projected_size, projected_count = [], size, count
        for item in candidates:
            if projected_size + incoming <= limit and projected_count + new_files <= MAX_CACHE_ENTRIES:
                break
            chosen.append(item)
            projected_size -= item["bytes"]; projected_count -= 1
        if projected_size + incoming > limit or projected_count + new_files > MAX_CACHE_ENTRIES:
            return False
        for item in chosen:
            try:
                self._file(item["sha"]).unlink(missing_ok=True)
            except OSError:
                continue
            db.execute("DELETE FROM blobs WHERE sha=?", (item["sha"],))
            size -= item["bytes"]; count -= 1
        return size + incoming <= limit and count + new_files <= MAX_CACHE_ENTRIES

    def _handle(self, db, item):
        key = item["sha"], item["width"], item["height"]
        old = self._handles.get(key)
        if old is not None:
            return old
        token = uuid.uuid4().hex
        db.execute("INSERT INTO pins VALUES(?,?,?)", (token, self._owner, item["sha"]))
        alpha = json.loads(item["alpha"])
        result = DiskImageRef(str(self._file(item["sha"])), item["sha"], item["bytes"], (item["width"], item["height"]),
                              tuple(alpha) if alpha is not None else None)
        self._handles[key] = result
        weakref.finalize(result, self._release_pin, token)
        return result

    def _release_pin(self, token):
        try:
            with self._lock, self._transaction() as db:
                db.execute("DELETE FROM pins WHERE token=? AND owner=?", (token, self._owner))
                self._remove_closed_owner(db, self._owner)
        except (OSError, sqlite3.Error):
            pass  # A later dead-PID check reclaims any interrupted cleanup.

    def put_png(self, data, *, image_size, key=None, alpha_bounds=_UNSET):
        size = tuple(image_size); _check_png(data, size)
        if alpha_bounds is _UNSET:
            # Normally the source worker supplies its already computed bounds.
            # This fallback also runs on the caller's worker, never during paint.
            with self.reserve_or_raise(size[0] * size[1] * 5, purpose="PNG alpha bounds staging"):
                from PIL import Image
                with Image.open(BytesIO(data)) as image:
                    alpha_bounds = image.convert("RGBA").getchannel("A").getbbox()
        if alpha_bounds is not None:
            alpha_bounds = tuple(alpha_bounds)
            if (len(alpha_bounds) != 4 or not all(isinstance(n, int) for n in alpha_bounds)
                    or not 0 <= alpha_bounds[0] < alpha_bounds[2] <= size[0]
                    or not 0 <= alpha_bounds[1] < alpha_bounds[3] <= size[1]):
                raise ResourceBudgetError("暫存圖片的可見範圍無效。")
        encoded_alpha = json.dumps(alpha_bounds)
        digest = hashlib.sha256(data).hexdigest()
        with self._lock, self._transaction() as db:
            self._assert_open(db); self._clean(db)
            if not self._policy(db)["disk_cache_enabled"]:
                raise DiskCacheFull("磁碟快取已停用；現有畫面仍可使用其暫存圖片。")
            item = db.execute("SELECT * FROM blobs WHERE sha=?", (digest,)).fetchone()
            target = self._file(digest)
            valid = False
            if item is not None and target.is_file() and target.stat().st_size == len(data):
                verifier = hashlib.sha256()
                with target.open("rb") as stream:
                    header = stream.read(24); verifier.update(header)
                    for block in iter(lambda: stream.read(65536), b""):
                        verifier.update(block)
                valid = (verifier.hexdigest() == digest and header[:8] == b"\x89PNG\r\n\x1a\n"
                         and (int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")) == size)
            if not valid:
                # Replacing a corrupt same-content entry is atomic; its existing
                # accounted bytes are retained, and no live pin is removed.
                if not self._evict(db, len(data) if item is None else 0, 1 if item is None else 0):
                    raise DiskCacheFull("磁碟快取額度已滿且圖片仍在使用中。請關閉其他 Reader 視窗或提高暫存額度；目前畫面會保留。")
                if shutil.disk_usage(self.runtime_dir).free < len(data) + 32 * 1024 ** 2:
                    raise DiskCacheFull("本機暫存磁碟空間不足；目前畫面會保留。")
                temporary = self._images / ("." + digest + "." + self._owner + ".tmp")
                try:
                    with temporary.open("wb") as stream:
                        stream.write(data)
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)
                db.execute("INSERT INTO blobs(sha,bytes,width,height,accessed,alpha) VALUES(?,?,?,?,?,?) "
                           "ON CONFLICT(sha) DO UPDATE SET accessed=excluded.accessed,alpha=excluded.alpha",
                           (digest, len(data), size[0], size[1], time.time(), encoded_alpha))
            db.execute("UPDATE blobs SET accessed=?,alpha=? WHERE sha=?", (time.time(), encoded_alpha, digest))
            if key is not None:
                alias = hashlib.sha256(str(key).encode("utf-8")).hexdigest()
                db.execute("INSERT INTO cache_keys VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET sha=excluded.sha,accessed=excluded.accessed", (alias, digest, time.time()))
                excess = db.execute("SELECT COUNT(*) FROM cache_keys").fetchone()[0] - 2 * MAX_CACHE_ENTRIES
                if excess > 0:
                    db.execute("DELETE FROM cache_keys WHERE key IN (SELECT key FROM cache_keys ORDER BY accessed LIMIT ?)", (excess,))
            return self._handle(db, db.execute("SELECT * FROM blobs WHERE sha=?", (digest,)).fetchone())

    def get_png(self, key):
        alias = hashlib.sha256(str(key).encode("utf-8")).hexdigest()
        with self._lock, self._transaction() as db:
            self._assert_open(db); self._clean(db)
            if not self._policy(db)["disk_cache_enabled"]:
                return None
            item = db.execute("SELECT blobs.* FROM blobs JOIN cache_keys USING(sha) WHERE cache_keys.key=?", (alias,)).fetchone()
            if item is None or item["alpha"] is None or not self._file(item["sha"]).is_file():
                return None
            db.execute("UPDATE blobs SET accessed=? WHERE sha=?", (time.time(), item["sha"]))
            return self._handle(db, item)

    def close(self):
        if getattr(self, "_closed", True):
            return
        self.finish_startup()
        with self._lock, self._transaction() as db:
            self._closed = True
            self._memory_reclaimers.clear()
            db.execute("UPDATE instances SET closing=1 WHERE owner=?", (self._owner,))
            self._remove_closed_owner(db, self._owner)

    def finish_startup(self):
        reservation = getattr(self, "_startup_reservation", None)
        self._startup_reservation = None
        if reservation is not None:
            reservation.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


SharedResourceBudget = ResourceBudget
