"""Chat titles (sohbet adları) for sessions — from the Claude desktop app's local store.

Why: the project FOLDER is ambiguous ("repo" — which repo? one workspace hosts many chats),
so the UI shows the CHAT TITLE the user sees in the desktop sidebar ("World Intelligence",
"Burnmeter", …). The desktop app persists one small JSON per session at:

  Windows:  %LOCALAPPDATA%/Claude-Data/claude_<id>/claude-code-sessions/<org>/<user>/local_<id>.json
            (older builds: %APPDATA%/Claude/claude-code-sessions/...)
  macOS:    ~/Library/Application Support/Claude/claude-code-sessions/...
  Linux:    ~/.config/Claude/claude-code-sessions/...

each carrying {cliSessionId, title, titleSource, ...}. cliSessionId == the session_id in
~/.claude/projects transcripts, so mapping is direct. Read-only, fail-silent (no desktop
app → no titles → the UI falls back to the folder name). Cached with a short TTL, and a
file is parsed again only when it changed. What was read is kept on disk too: every report
is built by a new process, and with 13,000 sessions reading them all again took it 11 s.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

_TTL_SECONDS = 30
_FIRST_READ_S = 3.0
_cache: dict = {"ts": 0.0, "map": {}}
_files: dict = {}   # path → (mtime_ns, size, session id, title, set by the user)
_INDEX = Path.home() / ".burnmeter" / "chat_titles.json"   # _files, for the next process


def _load_index() -> dict:
    try:
        data = json.loads(_INDEX.read_text(encoding="utf-8"))
        return {k: tuple(v) for k, v in data["files"].items() if len(v) == 5} if data.get("v") == 1 else {}
    except Exception:            # missing, damaged or of another shape: read the files again
        return {}


def _save_index(files: dict) -> None:
    tmp = _INDEX.with_name(f"{_INDEX.name}.{os.getpid()}.tmp")
    try:
        _INDEX.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"v": 1, "files": files}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _INDEX)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def _store_roots() -> list[Path]:
    roots: list[Path] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            roots.append(Path(appdata) / "Claude" / "claude-code-sessions")
        # Later desktop builds keep it per Windows account, in Claude-Data/claude_<id>.
        local = os.environ.get("LOCALAPPDATA")
        if local:
            roots.extend(sorted((Path(local) / "Claude-Data").glob("*/claude-code-sessions")))
    elif sys.platform == "darwin":
        roots.append(Path.home() / "Library" / "Application Support" / "Claude" / "claude-code-sessions")
    else:
        roots.append(Path.home() / ".config" / "Claude" / "claude-code-sessions")
    return [r for r in roots if r.is_dir()]


def load_chat_titles(roots: list[Path] | None = None) -> dict[str, str]:
    """session_id → chat title. TTL-cached; pass explicit roots to bypass the cache (tests)."""
    use_cache = roots is None
    if use_cache:
        now = time.time()
        if now - _cache["ts"] < _TTL_SECONDS:
            return _cache["map"]
        roots = _store_roots()
    global _files
    if use_cache and not _files:
        _files = _load_index()
    out: dict[str, str] = {}
    seen: dict = {}
    user_titled: dict[str, bool] = {}
    found = []
    for root in roots:
        try:
            for p in root.rglob("local_*.json"):
                try:
                    st = p.stat()
                    found.append((st.st_mtime_ns, st.st_size, str(p)))
                except OSError:
                    continue
        except OSError:
            continue
    # The very first read (no index yet) is the one a fresh install waits on: newest chats
    # first, for a few seconds. The next build reads the rest.
    found.sort(reverse=True)
    stop_at = time.monotonic() + _FIRST_READ_S if use_cache and not _files else None
    for mtime, size, path in found:
        try:
            hit = _files.get(path)
            if hit and hit[0] == mtime and hit[1] == size:
                sid, title, user_set = hit[2:]
            elif stop_at is not None and time.monotonic() > stop_at:
                break
            else:
                j = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
                sid = j.get("cliSessionId")
                title = (j.get("title") or "").strip()
                user_set = j.get("titleSource") == "user"
        except Exception:
            continue
        seen[path] = (mtime, size, sid, title, user_set)
        # user-set titles win over auto ones if both files exist for a session
        if sid and title and (sid not in out or (user_set and not user_titled.get(sid))):
            out[sid] = title
            user_titled[sid] = user_set
    changed, _files = seen != _files, seen
    if use_cache:
        if changed:
            _save_index(seen)
        _cache["map"] = out
        _cache["ts"] = time.time()
    return out


def enrich_report(rep: dict, titles: dict[str, str] | None = None) -> dict:
    """Attach chat titles to recent_turns[] and live_active_models_by_window[*].models[]
    (in place). Entries without a known session keep no 'chat' key → UI falls back."""
    t = titles if titles is not None else load_chat_titles()
    if not t:
        return rep
    for turn in rep.get("recent_turns") or []:
        c = t.get(turn.get("session_id") or "")
        if c:
            turn["chat"] = c
    for w in (rep.get("live_active_models_by_window") or {}).values():
        for m in (w or {}).get("models") or []:
            c = t.get(m.get("session_id") or "")
            if c:
                m["chat"] = c
    for s in rep.get("by_session") or []:
        c = t.get(s.get("session_id") or "")
        if c:
            s["chat"] = c
    return rep
