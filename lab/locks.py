"""An OS file lock held for a process's lifetime: liveness that survives PID reuse."""

from __future__ import annotations

import os
from pathlib import Path
from typing import IO


def hold_lock(path: Path) -> IO[bytes] | None:
    """Lock `path` until the returned file is closed; None when someone else holds it."""
    handle = path.open("ab")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def is_locked(path: Path) -> bool:
    if not path.exists():
        return False
    handle = hold_lock(path)
    if handle is None:
        return True
    handle.close()
    return False
