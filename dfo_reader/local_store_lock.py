"""Small cooperative locks for local JSON state shared by reader windows.

The one-byte sidecar is deliberately retained: deleting it after unlock could
let two writers lock different file objects. Game sources are never locked or
written by this helper.
"""
from contextlib import contextmanager
import errno
import math
import os
from pathlib import Path
import time


class LocalStoreLockError(OSError):
    pass


@contextmanager
def local_store_lock(path, timeout=5.0):
    """Hold a per-state-file process lock through read/check/atomic replace."""
    timeout = float(timeout)
    if not math.isfinite(timeout) or not 0 <= timeout <= 30:
        raise ValueError("Local state lock timeout must be between 0 and 30 seconds.")
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    sidecar = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + timeout
    with sidecar.open("a+b") as handle:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"\0")
            handle.flush()
        acquired = False
        while not acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LocalStoreLockError("另一個視窗正在儲存這份本機資料，請稍後再儲存；原檔未變更。") from exc
                time.sleep(min(0.02, remaining))
        try:
            yield
        finally:
            try:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                # Closing this handle also releases its process lock.
                pass
