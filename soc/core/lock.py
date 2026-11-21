"""Single-instance lock: the two tribal rules of fb-tools become code.

  * "scout --daemon and the cron patrol must not run at the same time"
  * "daemon and per-round drain must not run at the same time"
Double tempo is a behavioural tell (and the SKILL files warned about it in
prose, which every operator eventually forgot). Here the round-loop owner
holds state/.lock and anybody else's round is refused with rc=1.

Windows caveat that cost the old project a bug: os.kill(pid, 0) on Windows
TERMINATES the process (TerminateProcess) instead of probing it, so
liveness goes through kernel32.OpenProcess.
"""

import os
import time
from pathlib import Path


class LockHeld(Exception):
    pass


def _alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        QUERY_LIMITED = 0x1000
        SYNCHRONIZE = 0x00100000
        kernel32 = ctypes.windll.kernel32
        h = kernel32.OpenProcess(QUERY_LIMITED | SYNCHRONIZE, False, pid)
        if not h:
            return False
        kernel32.CloseHandle(h)
        return True
    try:
        os.kill(pid, 0)          # POSIX: real liveness probe (does NOT kill)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True             # exists, just not ours to signal
    except OSError:
        return False


def holder(path):
    """(pid, role) when a live process holds the lock, else (0, '')."""
    try:
        raw = Path(path).read_text(encoding="utf-8").strip()
    except (FileNotFoundError, IsADirectoryError, OSError):
        return 0, ""
    parts = raw.split()
    if not parts:
        return 0, ""
    pid, role = int(parts[0]), (parts[1] if len(parts) > 1 else "")
    if _alive(pid):
        return pid, role
    try:
        Path(path).unlink()      # stale lock from a dead process
    except OSError:
        pass
    return 0, ""


def acquire(path, role="round", wait_s=0.0, steal=False):
    """Take the lock. Raises LockHeld if somebody else is alive inside it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + max(0.0, wait_s)
    while True:
        pid, role_now = holder(path)
        if not pid or steal:
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w") as f:
                    f.write(f"{os.getpid()} {role}")
                return True
            except FileExistsError:
                if time.time() < deadline:
                    time.sleep(0.3)
                    continue
                if not steal:
                    raise
        if time.time() < deadline:
            time.sleep(0.3)
            continue
        raise LockHeld(f"lock held by pid {pid} ({role_now or 'unknown'}): "
                       f"{path}")


def release(path):
    """Release, but never clobber another process's lock."""
    try:
        pid, _ = holder(path)
        if pid and pid != os.getpid():
            return False
        Path(path).unlink()
    except (OSError, ValueError):
        return False
    return True
