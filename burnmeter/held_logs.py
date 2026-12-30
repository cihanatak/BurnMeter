"""Logs that are slow to open, kept open between refreshes.

A virus scanner reads a file when a program opens it after it changed, and the open waits.
Almost always that takes no time, but Kaspersky spent 92 to 95 seconds on one 121 MB chat log
(31 Dec 2026), while a 328 MB one opened at once. The chat of an active session changes every
few seconds and every refresh is built by a new process, so each refresh paid it again.

Reading through a handle that is already open is never held up, new lines included. So:

- the worker times each open and names the slow ones in its report (`_meta.slow_logs`);
- the server opens those once, in the background, and keeps them open;
- it hands the open handles to the next workers (`handles`), and names the logs it is still
  opening (`not_ready`): the worker shows those chats as it last read them.

Their names are kept in ~/.burnmeter, so the next launch starts opening them right away.
"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import BinaryIO, Optional

SLOW_OPEN_S = 3.0          # an open that took this long was held up
_MAX_HELD = 12             # chats kept open at most, the last changed ones
_IDLE_S = 6 * 3600         # a log that hasn't changed for this long is let go


def open_shared(path) -> BinaryIO:
    """Open for reading without keeping anyone else from renaming or deleting the file:
    Python's own open() does on Windows, and these stay open for hours."""
    if sys.platform != "win32":
        return open(path, "rb", buffering=0)
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = k32.CreateFileW(str(path), 0x80000000, 0x7, None, 3, 0x80, None)   # read; share all; existing
    if h is None or h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY), "rb", buffering=0)


def handle_of(fh: BinaryIO) -> int:
    """What a child process needs to use this open file: the OS handle on Windows, else the fd."""
    if sys.platform == "win32":
        import msvcrt
        return msvcrt.get_osfhandle(fh.fileno())
    return fh.fileno()


def reader(handle: int, path) -> Optional[BinaryIO]:
    """In the worker: an inherited handle as a buffered file at its start. None when it isn't
    this log any more (replaced since, or not inherited), so the caller opens it as usual."""
    try:
        fd = handle
        if sys.platform == "win32":
            import msvcrt
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
        here, there = os.fstat(fd), os.stat(path)
        if (here.st_ino, here.st_dev) != (there.st_ino, there.st_dev):
            return None
        os.lseek(fd, 0, os.SEEK_SET)
        return io.BufferedReader(io.FileIO(fd, "rb", closefd=False), 1 << 20)
    except (OSError, ValueError, OverflowError):
        return None


class LogAccess:
    """The worker's side: how it opens each log. `held` is what the server sent
    ({"handles": {path: handle}, "not_ready": [path, …]}), or None without a server."""

    def __init__(self, held: Optional[dict] = None):
        held = held if isinstance(held, dict) else {}
        self._handles = dict(held.get("handles") or {})
        self.not_ready = set(held.get("not_ready") or ())
        self.slow: list[str] = []         # opened here, and held up
        self.waiting = 0                  # shown as last read, because still being opened

    def open(self, path: Path) -> BinaryIO:
        key = str(path)
        if key in self._handles:
            fh = reader(self._handles[key], path)
            if fh is not None:
                return fh
        began = time.monotonic()
        fh = open(path, "rb")
        if time.monotonic() - began >= SLOW_OPEN_S:
            self.slow.append(key)
        return fh

    def stats(self) -> dict:
        return {"slow_logs": self.slow, "waiting_logs": self.waiting}


class HeldLogs:
    """The server's side: which logs are slow to open, and those it has open."""

    def __init__(self, names_file: Optional[Path] = None, opener=open_shared):
        self._names_file = names_file
        self._opener = opener
        self._lock = threading.Lock()
        self._open: dict[str, BinaryIO] = {}
        self._opening: set[str] = set()

    def start(self) -> None:
        """At launch: begin opening the logs that were slow last time."""
        try:
            names = json.loads(self._names_file.read_text(encoding="utf-8")) if self._names_file else []
        except (OSError, ValueError):
            names = []
        self.add([n for n in names if isinstance(n, str)] if isinstance(names, list) else [])

    def add(self, paths) -> None:
        """Open these in the background, one thread each, and keep them open."""
        for path in list(paths or [])[:_MAX_HELD]:
            with self._lock:
                if path in self._open or path in self._opening or not _recent(path):
                    continue
                self._opening.add(path)
            threading.Thread(target=self._hold, args=(path,), name="burnmeter-hold-log", daemon=True).start()

    def _hold(self, path: str) -> None:
        fh = None
        try:
            fh = self._opener(path)
        except OSError:
            pass
        with self._lock:
            self._opening.discard(path)
            if fh is not None:
                self._open[path] = fh
        self._save()

    def for_worker(self) -> tuple[dict[str, int], list[str]]:
        """(path → handle to pass on, paths still being opened). Lets go of idle and gone logs."""
        with self._lock:
            keep = sorted((p for p in self._open if _recent(p) and _same(self._open[p], p)),
                          key=_mtime, reverse=True)[:_MAX_HELD]
            for path in [p for p in self._open if p not in keep]:
                _close(self._open.pop(path))
            return {p: handle_of(self._open[p]) for p in keep}, sorted(self._opening)

    def close(self) -> None:
        with self._lock:
            for fh in self._open.values():
                _close(fh)
            self._open.clear()

    def _save(self) -> None:
        if self._names_file is None:
            return
        with self._lock:
            names = sorted(set(self._open) | self._opening)
        tmp = self._names_file.with_name(f"{self._names_file.name}.{os.getpid()}.tmp")
        try:
            self._names_file.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(names), encoding="utf-8")
            os.replace(tmp, self._names_file)
        except OSError:
            pass


def _mtime(path: str) -> float:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


def _same(fh, path: str) -> bool:
    """Is this still the file at that path, not one that replaced it?"""
    try:
        a, b = os.fstat(fh.fileno()), os.stat(path)
        return (a.st_ino, a.st_dev) == (b.st_ino, b.st_dev)
    except (OSError, ValueError):
        return False


def _recent(path: str) -> bool:
    return time.time() - _mtime(path) < _IDLE_S


def _close(fh) -> None:
    try:
        fh.close()
    except OSError:
        pass
