"""Tiny stdlib HTTP server that serves the dashboard + JSON API.

Local-only by default (binds to 127.0.0.1). No third-party deps, and the page
loads nothing remote: Chart.js 4.4.7 (MIT) is bundled in ./static.
"""
from __future__ import annotations

import argparse
import atexit
import ipaddress
import json
import os
import sys
import threading
import uuid
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, parse_qs

from . import __version__
from .parser import CLAUDE_PROJECTS_DIR, load_records
from .codex_parser import CODEX_SESSIONS_DIR, load_codex_records
from . import codex_parser as _codex_parser, parser as _parser
from .analytics import build_report
from .held_logs import HeldLogs


if getattr(sys, "frozen", False):
    # PyInstaller bundle: data is added at <_MEIPASS>/burnmeter/static.
    STATIC_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "burnmeter" / "static"
else:
    STATIC_DIR = Path(__file__).resolve().parent / "static"   # burnmeter/static (paket içi — pip-install'da da bulunur)
LANDING_FILE = STATIC_DIR.parent.parent / "docs" / "index.html"   # repo_root/docs/index.html — web-deploy ile TEK kaynak (drift yok); pip-install'da yoksa graceful 404


def _is_loopback(addr: str) -> bool:
    """True for a client on this very machine (127.0.0.0/8, ::1, ::ffff:127.0.0.1)."""
    import ipaddress
    try:
        ip = ipaddress.ip_address((addr or "").split("%", 1)[0])
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


class _Cache:
    """Memoized report cache backed by a short-lived BUILD WORKER subprocess.

    RAM disiplini (commercial-grade): the heavy load+build (~half-a-million
    records, ~800MB transient) runs in `python -m burnmeter._worker`, which prints
    the report JSON and EXITS — so the OS reclaims that memory immediately. This
    long-running server only ever caches the small report JSON (~0.5MB). RSS
    stays tiny and bounded; no streaming-aggregate rewrite, zero logic change.

    `worker_config` is the JSON config sent to the worker (source + dirs).
    Falls back to the in-process `loader`+`build_fn` if the worker fails.
    """

    def __init__(self, projects_dir: Path, ttl_seconds: int = 15,
                 extra_roots: Optional[list[Path]] = None, loader=None,
                 worker_config: Optional[dict] = None,
                 quick_config: Optional[dict] = None,
                 cache_file: Optional[Path] = None,
                 snapshot_file: Optional[Path] = None, held: Optional[HeldLogs] = None):
        self.projects_dir = projects_dir
        self.extra_roots = extra_roots or []
        self.ttl = ttl_seconds
        self.worker_config = worker_config
        # Merged into worker_config for the quick report (recent logs only) that the
        # dashboard shows while the first full read runs. Only when `cache_file`, the
        # parser's per-file cache, doesn't exist yet: that is a fresh install. With it,
        # a restart's build reads only the changed logs and is quick anyway.
        self.quick_config = quick_config
        self.cache_file = cache_file
        self._loader = loader or (
            lambda: load_records(self.projects_dir, extra_roots=self.extra_roots)
        )
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()   # single-flight: 1 rebuild at a time
        self._report = None
        self._report_key = None
        self._report_at = 0.0
        self._build_s = 0.0           # how long the last full build took
        # The first build of a cold cache (a fresh install reads its whole history):
        self._partial = None          # the quick report, until the full one is in
        self._partial_key = None
        self._progress_path = None    # the worker's progress file while it reads
        self._cold_started = None     # when that build started
        self._cold_failed_at = 0.0    # when one last failed (no instant retry loop)
        self._cold_error = None
        self._cold_fresh = False      # no parse cache on disk: a fresh install's first read
        # The newest full report, kept on disk: the next launch shows it at once (marked
        # stale) while its own first build reads what changed (45 s on the maker's PC).
        self.snapshot_file = snapshot_file
        self._stale = None            # (report, key) from the last run, until a build is in
        self._stale_loaded = False
        self._snap_saved = 0.0
        # Logs a virus scanner holds up at every open, kept open here for the workers.
        self.held = held

    def _load_snapshot(self):
        """The last run's report, marked stale. Only one this version built: another
        version's report may not have what this version's page reads."""
        self._stale_loaded = True
        if self.snapshot_file is None:
            return
        try:
            snap = json.loads(self.snapshot_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if (not isinstance(snap, dict) or snap.get("version") != __version__
                or snap.get("config") != self.worker_config
                or not isinstance(snap.get("report"), dict)):
            return
        rep = snap["report"]
        rep["_meta"] = {**(rep.get("_meta") or {}), "stale": True, "as_of": snap.get("built_at")}
        self._stale = (rep, tuple(snap.get("key") or ()))

    def _save_snapshot(self, report, key):
        """Keep the newest full report on disk for the next launch: at most every 5 min,
        and through a temp file, so a launch never reads half of one."""
        if self.snapshot_file is None or time.time() - self._snap_saved < _SNAPSHOT_EVERY_S:
            return
        self._snap_saved = time.time()
        tmp = self.snapshot_file.with_name(self.snapshot_file.name + ".tmp")
        try:
            self.snapshot_file.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"version": __version__, "key": list(key),
                                       "config": self.worker_config,
                                       "built_at": time.time(), "report": report},
                                      default=str, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.snapshot_file)
        except (OSError, TypeError, ValueError) as e:
            sys.stderr.write(f"[burnmeter] report snapshot not saved: {e}\n")

    def _run_worker(self, overrides: Optional[dict] = None,
                    progress_path: Optional[str] = None,
                    timeout: int = 1200, low_priority: bool = False) -> Optional[dict]:
        """Spawn the build worker; return its report dict or None on failure.

        Config and result go through TEMP FILES (env vars), not stdin/stdout — a
        frozen --windowed (no-console) worker has no usable std streams and
        writing the report to stdout crashed with OSError [Errno 22]."""
        import subprocess
        import tempfile
        from ._proc import LOW_PRIORITY, NO_WINDOW, pass_handles
        # Frozen (PyInstaller) exe has no `python -m`: re-invoke the exe with a
        # `_worker` arg, which the frozen entry routes to burnmeter._worker.main().
        if getattr(sys, "frozen", False):
            worker_argv = [sys.executable, "_worker"]
        else:
            worker_argv = [sys.executable, "-m", "burnmeter._worker"]
        in_fd, in_path = tempfile.mkstemp(suffix=".json", prefix="bm-wk-in-")
        os.close(in_fd)
        out_fd, out_path = tempfile.mkstemp(suffix=".json", prefix="bm-wk-out-")
        os.close(out_fd)
        handles, not_ready = self.held.for_worker() if self.held else ({}, [])
        try:
            Path(in_path).write_text(json.dumps({**(self.worker_config or {}), **(overrides or {}),
                                                 "held": {"handles": handles, "not_ready": not_ready}}),
                                     encoding="utf-8")
            env = dict(os.environ, BURNMETER_WORKER_IN=in_path,
                       BURNMETER_WORKER_OUT=out_path, PYTHONUTF8="1",
                       BURNMETER_WORKER_PARENT=str(os.getpid()))   # it exits if we die
            if progress_path:
                env["BURNMETER_WORKER_PROGRESS"] = progress_path
            proc = subprocess.run(
                worker_argv, capture_output=True, text=True, timeout=timeout,
                # NO_WINDOW: no cmd flash per rebuild
                creationflags=NO_WINDOW | (LOW_PRIORITY if low_priority else 0), env=env,
                **pass_handles(handles.values()),
            )
            if proc.returncode != 0:
                sys.stderr.write(f"[burnmeter] worker rc={proc.returncode}: {(proc.stderr or '')[:300]}\n")
                return None
            report = json.loads(Path(out_path).read_text(encoding="utf-8"))
            slow = (report.get("_meta") or {}).pop("slow_logs", None)
            if self.held:
                self.held.add(slow)
            return report
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as e:
            sys.stderr.write(f"[burnmeter] worker failed: {e}\n")
            return None
        finally:
            for p in (in_path, out_path):
                try:
                    os.unlink(p)
                except Exception:
                    pass

    def _do_build(self, build_fn, key, progress_path: Optional[str] = None,
                  timeout: int = 1200, low_priority: bool = False):
        """Run the heavy build (worker subprocess, RAM-bounded; in-process on
        worker failure) and store it. Assumes self._build_lock is held."""
        report = None
        began = time.time()
        if self.worker_config is not None:
            # heavy work in a process that then dies
            report = self._run_worker(progress_path=progress_path, timeout=timeout,
                                      low_priority=low_priority)
        if report is None:
            # Fallback: in-process (records discarded right after to limit RSS).
            records, stats, intents, errors = self._loader()
            report = build_fn(records, stats, time.time(), intents, errors)
            records = None
            import gc; gc.collect()
        # Before it's served: the handler adds to its _meta while it's being written.
        self._save_snapshot(report, key)
        with self._lock:
            self._report = report
            self._report_key = key
            self._report_at = time.time()
            self._build_s = self._report_at - began
            self._stale = None
        return report

    def _fresh_for(self) -> float:
        """How long a report counts as fresh. Rest at least 1.5 times as long as the build
        took: with 340,000 calls a build takes about a minute, and a fixed 30 s kept one CPU
        core busy three quarters of the time for as long as the window was open."""
        return max(self.ttl, 1.5 * self._build_s)

    def _bg_rebuild(self, build_fn, key):
        """Refresh the cache off the request path; release the build lock after."""
        try:
            self._do_build(build_fn, key, low_priority=True)
        except Exception as e:                # never let a bg thread die silently
            sys.stderr.write(f"[burnmeter] bg rebuild failed: {e}\n")
        finally:
            self._build_lock.release()

    def get_report(self, build_fn, key, force: bool = False):
        """Return a memoized report. Built via worker subprocess (RAM-bounded)
        when worker_config is set; else in-process.

        SINGLE-FLIGHT + BACKGROUND stale-while-revalidate. The codex build is
        heavy (~30s over ~0.5M records); the dashboard's 10s auto-refresh would
        otherwise (a) stampede the cache on every TTL expiry → N concurrent
        ~800MB builds → OOM + total server hang, and (b) block the source-switch
        request for the whole build → frozen UI. So a stale-but-present report is
        returned INSTANTLY and refreshed in ONE background thread; only a cold
        cache (first load) or an explicit ?refresh=1 blocks on the build."""
        now = time.time()
        have = self._report is not None and self._report_key == key
        if have and not force and (now - self._report_at) <= self._fresh_for():
            return self._report                       # fresh

        if force:
            # Manual refresh: rebuild synchronously, serialized with bg builds.
            with self._build_lock:
                if (self._report is not None and self._report_key == key
                        and (time.time() - self._report_at) <= self.ttl):
                    return self._report               # a bg build just refreshed it
                return self._do_build(build_fn, key)

        if have:
            # Stale: serve instantly, refresh in the background (single-flight).
            if self._build_lock.acquire(blocking=False):
                try:
                    threading.Thread(target=self._bg_rebuild, args=(build_fn, key),
                                     daemon=True).start()
                except RuntimeError as e:             # thread couldn't start
                    self._build_lock.release()
                    # Never swallow this silently: repeated start failures mean the
                    # cache is being served stale FOREVER (looks like a frozen app).
                    sys.stderr.write(f"[burnmeter] bg rebuild thread failed to start "
                                     f"(serving stale): {e}\n")
            return self._report

        # Cold cache (nothing usable yet): must build now, serialized.
        with self._build_lock:
            if self._report is not None and self._report_key == key:
                return self._report                   # another thread built it
            return self._cold_build(build_fn, key)

    def _cold_build(self, build_fn, key):
        """The first build of a cold cache; the build lock is held. On a fresh install
        it reads the whole history (minutes on a big one), so the dashboard doesn't wait
        on it (peek): with no parse cache on disk yet, a quick report of the last day's
        logs goes up first, and the full read writes its progress to a file that the
        loading screen shows."""
        import tempfile
        self._cold_started = time.time()
        self._cold_error = None
        fd, prog = tempfile.mkstemp(suffix=".json", prefix="bm-wk-progress-")
        os.close(fd)
        try:
            fresh = self.cache_file is not None and not self.cache_file.exists()
            self._cold_fresh = fresh
            Path(prog).write_text(json.dumps({"phase": "quick" if fresh else "reading"}),
                                  encoding="utf-8")
            self._progress_path = prog
            if fresh and self.worker_config is not None and self.quick_config is not None:
                quick = self._run_worker(self.quick_config, timeout=300)
                if quick is not None:
                    quick["_meta"] = {**(quick.get("_meta") or {}), "partial": True}
                    with self._lock:
                        self._partial, self._partial_key = quick, key
            # No 20-minute cap here: a slow PC's first read may need longer, and a
            # killed worker meant reading everything again in-process.
            return self._do_build(build_fn, key, progress_path=prog, timeout=4 * 3600)
        except Exception as e:
            self._cold_error = str(e)
            self._cold_failed_at = time.time()
            raise
        finally:
            self._progress_path = None
            with self._lock:
                if self._report is not None and self._report_key == key:
                    self._partial = self._partial_key = None
            for p in (prog, prog + ".tmp"):
                try:
                    os.unlink(p)
                except OSError:
                    pass

    def _bg_cold(self, build_fn, key):
        """_cold_build off the request path; release the build lock after."""
        try:
            if not (self._report is not None and self._report_key == key):
                self._cold_build(build_fn, key)
        except Exception as e:
            sys.stderr.write(f"[burnmeter] first build failed: {e}\n")
        finally:
            self._build_lock.release()

    def peek(self, build_fn, key, wait_s: float = 3.0):
        """get_report for the dashboard, which must never wait long on a cold build.

        Returns (report, interim, progress). With a report (fresh, or stale and being
        refreshed): (report, None, None). Without one, the first build is started in
        the background if nothing is building yet; the last run's report (_meta.stale)
        is returned at once, else a small history that's read within `wait_s` is returned
        as usual; else (None, the quick report (_meta.partial) once it's built, the first
        build's progress)."""
        if self._report is not None and self._report_key == key:
            return self.get_report(build_fn, key), None, None
        if not self._stale_loaded:
            self._load_snapshot()
        if time.time() - self._cold_failed_at >= 30 and self._build_lock.acquire(blocking=False):
            try:
                threading.Thread(target=self._bg_cold, args=(build_fn, key), daemon=True).start()
            except RuntimeError as e:
                self._build_lock.release()
                sys.stderr.write(f"[burnmeter] first build thread failed to start: {e}\n")
        stale = self._stale[0] if self._stale and self._stale[1] == key else None
        until = time.monotonic() + (0 if stale is not None else wait_s)
        while time.monotonic() < until:
            if self._report is not None and self._report_key == key:
                return self._report, None, None
            time.sleep(0.05)
        if self._report is not None and self._report_key == key:
            return self._report, None, None
        with self._lock:
            quick = self._partial if self._partial_key == key else None
        return None, stale if stale is not None else quick, self.progress()

    def progress(self) -> dict:
        """What the loading screen shows while the first build runs: the worker's counts
        (files_done/files_total, bytes_done/bytes_total, phase), seconds so far, and an
        estimate of the seconds left once enough has been read to judge."""
        path = self._progress_path
        out: dict = {}
        if path:
            try:
                out = json.loads(Path(path).read_text(encoding="utf-8") or "{}")
            except (OSError, ValueError):
                out = {}
        out["building"] = bool(path)
        out["fresh"] = bool(path and self._cold_fresh)
        if path and self._cold_started:
            out["elapsed_s"] = round(time.time() - self._cold_started, 1)
        done, total = out.get("bytes_done") or 0, out.get("bytes_total") or 0
        started = out.get("started_at")
        if out.get("phase") == "reading" and started and total and done >= 0.02 * total:
            spent = max(time.time() - started, 0.1)
            out["eta_s"] = round(spent * (total - done) / done)
        if self._cold_error:
            out["error"] = self._cold_error
        return out


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: dict):
    # Compact JSON: the dashboard polls /api/report every 10s and the report grows
    # with history — pretty-printing was pure per-request CPU + payload overhead.
    body = json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _file_response(handler: BaseHTTPRequestHandler, path: Path, content_type: str):
    if not path.exists() or not path.is_file():
        handler.send_error(404, "Not found")
        return
    data = path.read_bytes()
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


# How long the dashboard's /api/report waits on a first build before it answers 202 and
# the progress: a small history is read in that time and skips the loading screen.
_FIRST_BUILD_WAIT_S = 3.0

# Each source's newest full report is kept here for the next launch, at most every 5 min.
_SNAPSHOT_DIR = Path.home() / ".burnmeter"
_SNAPSHOT_EVERY_S = 300.0

# Per-process identity, set by setup_server() and echoed by /api/health. The
# single-instance guard matches THIS token so it recognises the exact instance
# the pidfile describes (not merely "a" Burnmeter on that port).
_INSTANCE_TOKEN: Optional[str] = None

# One-click update progress, echoed by /api/health so the dashboard can tell an
# update that finished from one that never started (a frozen build once replied
# "✓ Updated" after an updater that had exited on its first argument).
_UPDATE_STATE: dict = {}

# Set by the active launcher to a callable that cleanly stops THIS instance:
# icon.stop in tray mode, server.shutdown in console mode. trigger_restart() calls
# it so a one-click update can exit gracefully and a relauncher rebinds the port.
_RESTART_HOOK = None


def make_handler(cache: _Cache, codex_cache: Optional[_Cache] = None):

    def pick_cache(qs):
        src = (qs.get("source", ["claude"])[0] or "claude").lower()
        if src == "codex" and codex_cache is not None:
            return codex_cache, "codex"
        return cache, "claude"

    POLL_SESSIONS = 200   # chats in each /api/report; the full list only grows

    def _builder(source, plan):
        def _build(records, stats, loaded_at, intents, error_events):
            rep = build_report(records, plan=plan, user_intents=intents,
                               error_events=error_events, source=source)
            rep["_meta"] = {**stats, "source": source}
            if source == "codex" and stats.get("rate_limits"):
                rep["codex_rate_limits"] = stats["rate_limits"]
            # NOTE: chat-title enrichment lives INSIDE build_report (analytics) — the single
            # choke point. Do NOT hook it here: with worker_config set this callback is only
            # the fallback path and the worker build would miss it (bit us in 0.1.73 dev).
            return rep
        return _build

    def build_for(source, plan, force=False):
        """Cached report for a source (worker-backed). Used by /api/report
        and /api/statusline so both share one RAM-bounded build per TTL."""
        sel = codex_cache if (source == "codex" and codex_cache) else cache
        return sel.get_report(_builder(source, plan), key=(source, plan), force=force)

    def peek_for(source, plan, wait_s=None):
        """build_for that never waits long on a first build: (report, quick, progress)."""
        sel = codex_cache if (source == "codex" and codex_cache) else cache
        return sel.peek(_builder(source, plan), key=(source, plan),
                        wait_s=_FIRST_BUILD_WAIT_S if wait_s is None else wait_s)

    # Pro sync. The free Firebase plan has 20k writes and 50k reads a day for every
    # account together, so the dashboard's reads are cached for minutes, and pushes go
    # through firebase_sync.AutoPush: a changed snapshot, at most every 10 min.
    from . import firebase_sync as _fb
    autopush = _fb.AutoPush()
    SYNC_PULL_TTL_S = 5 * 60          # a pull reads every device doc of the account
    SYNC_SLOW_TTL_S = 30 * 60         # ...and while the plan or quota is the problem
    STATUS_TTL_S = 10 * 60            # verified + plan: an Identity Toolkit lookup + 1 read
    sync_cache = {"data": None, "ts": 0.0}
    status_cache = {"data": None, "ts": 0.0, "uid": None}

    def _sync_snapshot(cfg):
        # snapshot_from_reports (in sync.py) builds the metadata-only blob from the cached
        # reports (no re-parse); firebase_sync encrypts it (E2E) before it leaves.
        from . import sync as _sync
        reports = {}
        for s in ("claude", "codex"):
            if s == "codex" and codex_cache is None:
                continue
            try:
                reports[s] = build_for(s, None)
            except Exception:
                pass
        return _sync.snapshot_from_reports(cfg, reports)

    def _sync_autopush():
        time.sleep(60)   # let the first report build
        while True:
            try:
                cfg = _fb.load_config()
                if _fb.is_configured(cfg) and not cfg.get("signed_out") and autopush.due(cfg):
                    autopush.push(cfg, _sync_snapshot(cfg))
            except Exception:
                pass
            time.sleep(30)
    threading.Thread(target=_sync_autopush, daemon=True).start()

    # Local pre-limit ALERTS: every ~60s evaluate the cached reports and push to
    # the user's OWN webhook/Slack/email on an upward threshold crossing. Runs
    # entirely locally (no phone-home) and reuses the cached reports (no re-parse).
    # No-op unless ~/.config/burnmeter/alerts.json is configured + enabled.
    def _alert_watch():
        from . import alerts as _alerts
        state: dict = {}
        while True:
            time.sleep(60)
            try:
                cfg = _alerts.load_config()
                if not _alerts.is_enabled(cfg):
                    continue
                reports = {}
                for s in (cfg.get("sources") or ["claude", "codex"]):
                    if s == "codex" and codex_cache is None:
                        continue
                    try:
                        reports[s] = build_for(s, None)
                    except Exception:
                        pass
                state = _alerts.check_and_fire(reports, cfg, state)
            except Exception:
                pass
    threading.Thread(target=_alert_watch, daemon=True).start()

    class Handler(BaseHTTPRequestHandler):
        # Socket idle timeout. Without it, a client that connects and then stalls
        # (suspended tab, sleeping laptop, AV proxy holding the socket) pins its
        # handler THREAD forever; over days those leak until Thread.start() fails
        # and the report cache silently freezes. 60s is 6× the poll cadence, and it
        # only bounds socket WAITS (recv/send), never a long in-handler build.
        timeout = 60

        # Keep the terminal clean for end users. The dashboard polls /api/report
        # every 10s; and if another service on the machine expects this port, its
        # pollers (/health, /favicon.ico, foreign API paths) hammer us with 404s.
        # Logging all of that drowns the "Burnmeter is running: <link>" banner.
        # Log ONLY genuine server errors (>=500); 2xx and 4xx (incl. foreign 404s)
        # stay silent.
        def log_request(self, code="-", size="-"):
            try:
                c = int(code)
            except (TypeError, ValueError):
                c = 0
            if c >= 500:
                self.log_message('"%s" %s', self.requestline, str(code))

        def log_error(self, format, *args):
            # send_error() also logs (e.g. "code 404, message Not found"). Suppress
            # client errors (4xx) — foreign pollers / favicon shouldn't flood the
            # terminal — but keep genuine server errors (5xx) and uncoded errors.
            code = args[0] if args else None
            if isinstance(code, int) and code < 500:
                return
            self.log_message(format, *args)

        def log_message(self, format, *args):
            sys.stderr.write("[burnmeter] %s - %s\n" % (
                self.address_string(), format % args
            ))

        # ---- DNS-rebinding guard (applies to every /api/* request) ----
        # A page on evil.com can flip its own DNS to 127.0.0.1; the browser then
        # treats this server as SAME-ORIGIN, so CORS stops applying and a custom
        # header is no longer proof of our own dashboard. The one thing the
        # attacker cannot forge is the Host header: the browser sends the name the
        # user navigated to. So we accept loopback, the exact address we are bound
        # to (a power user serving a LAN), and bare IP literals on a wildcard bind
        # — but never a hostname, which is precisely what rebinding must use.
        # BURNMETER_ALLOWED_HOSTS (comma-separated) is the escape hatch for anyone
        # fronting Burnmeter with a real name or reverse proxy.
        def _api_host_ok(self) -> bool:
            raw = (self.headers.get("Host") or "").strip()
            host = raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw
            if host.startswith("[") and "]" in host:          # [::1]:7654
                host = host[1:host.index("]")]
            elif raw.count(":") > 1 and "]" not in raw:       # bare IPv6, no port
                host = raw
            host = host.strip().lower()
            if host in ("127.0.0.1", "localhost", "::1"):
                return True
            extra = os.environ.get("BURNMETER_ALLOWED_HOSTS", "")
            if host and host in {h.strip().lower() for h in extra.split(",") if h.strip()}:
                return True
            try:
                bound = str(self.server.server_address[0])
            except Exception:
                bound = ""
            if bound in ("0.0.0.0", "::", ""):
                # Wildcard bind: any literal IP is a user typing an address; a NAME
                # never legitimately reaches us here.
                try:
                    ipaddress.ip_address(host)
                    return True
                except ValueError:
                    return False
            return host == bound.lower()

        def _reject_foreign_host(self, path: str) -> bool:
            """True (and the 403 is already sent) when this /api/ call must not run."""
            if not path.startswith("/api/"):
                return False
            if self._api_host_ok():
                return False
            _json_response(self, 403, {"ok": False, "message": "forbidden: host not allowed"})
            return True

        def do_POST(self):
            path = urlparse(self.path).path
            if self._reject_foreign_host(path):
                return
            if path == "/api/update":
                # One-click self-update from the dashboard. CSRF guard: a random
                # web page can't set this custom header without a CORS preflight
                # (which we never grant), so only our own same-origin dashboard
                # reaches the pip install. Source is the fixed official repo.
                if self.headers.get("X-Burnmeter-Update") != "1":
                    _json_response(self, 403, {"ok": False, "message": "forbidden"})
                    return
                # Opened to the network (--host 0.0.0.0) the page may be read from another
                # machine; installing software stays with this one.
                if not _is_loopback(self.client_address[0]):
                    _json_response(self, 403, {"ok": False, "message":
                                               "update Burnmeter on the computer it runs on"})
                    return
                # Return INSTANTLY, then a DETACHED updater stops this server, runs
                # pip, and relaunches. We must NOT run pip inside this request: the
                # server runs FROM site-packages, and pip --force-reinstall replacing
                # those in-use files (Windows) hangs → the long request never returns
                # → the dashboard shows a false "couldn't reach". The dashboard polls
                # /api/health and reloads when the new version is up.
                host, port = self.server.server_address[0], self.server.server_address[1]
                try:
                    length = int(self.headers.get("Content-Length", 0) or 0)
                    body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                    version = str(body.get("version") or "") if isinstance(body, dict) else ""
                except Exception:
                    version = ""
                _UPDATE_STATE.clear()
                _UPDATE_STATE.update(state="starting", version=version, error=None)
                _json_response(self, 200, {"ok": True, "message": "Updating — Burnmeter will restart…"})
                def _go():
                    time.sleep(0.6)        # let the response flush first
                    # Don't swallow a spawn failure silently — the UI already got 200 and is
                    # polling /api/health, so report and log WHY no restart happened (else
                    # "updating…" hangs forever with no diagnostic).
                    try:
                        if getattr(sys, "frozen", False):
                            # A frozen build has no Python for `-m burnmeter _update`; it
                            # updates by running the release installer instead.
                            from . import updater
                            _UPDATE_STATE["state"] = "downloading"
                            if not updater.run_installer_update(updater.installer_url(version)):
                                raise RuntimeError(
                                    f"the v{version or 'latest'} installer could not be downloaded or started")
                        elif not _spawn_update(host, port, version):
                            raise RuntimeError("_spawn_update returned False")
                        _UPDATE_STATE["state"] = "restarting"
                    except Exception as e:
                        _UPDATE_STATE.update(state="failed", error=str(e) or repr(e))
                        try:
                            from datetime import datetime as _dt
                            p = Path.home() / ".burnmeter" / "update_error.log"
                            p.parent.mkdir(parents=True, exist_ok=True)
                            with open(p, "a", encoding="utf-8") as f:
                                f.write(_dt.now().isoformat() + " update spawn failed: " + repr(e) + "\n")
                        except Exception:
                            pass
                threading.Thread(target=_go, daemon=True).start()
                return

            if path == "/api/alerts/config":
                # Save alert destinations from the dashboard (webhook / Slack / SMTP email).
                # Same CSRF+Host guards as the Pro endpoints (may carry an SMTP password).
                if self.headers.get("X-Burnmeter-Alerts") != "1":
                    _json_response(self, 403, {"ok": False, "error": "forbidden"})
                    return
                if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost", "::1"):
                    _json_response(self, 403, {"ok": False, "error": "forbidden host"})
                    return
                try:
                    from . import alerts as _alerts
                    length = int(self.headers.get("Content-Length", 0) or 0)
                    body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                    old = _alerts.load_config()
                    dests = body.get("destinations") or {}
                    email = dests.get("email") or {}
                    # Empty password on save = "keep the stored one" (the UI never reads it back).
                    if email and not email.get("password"):
                        old_pw = ((old.get("destinations") or {}).get("email") or {}).get("password")
                        if old_pw:
                            email["password"] = old_pw
                    cfg = {
                        "enabled": bool(body.get("enabled")),
                        "sources": body.get("sources") or ["claude", "codex"],
                        "destinations": {k: v for k, v in {
                            "webhook_url": (dests.get("webhook_url") or "").strip(),
                            "slack_webhook_url": (dests.get("slack_webhook_url") or "").strip(),
                            "email": email if email.get("to") else None,
                        }.items() if v},
                    }
                    _alerts.save_config(cfg)
                    _json_response(self, 200, {"ok": True})
                except Exception as e:
                    _json_response(self, 500, {"ok": False, "error": str(e)})
                return

            if path == "/api/alerts/test":
                # Fire a test alert at every configured destination (ignores thresholds).
                if self.headers.get("X-Burnmeter-Alerts") != "1":
                    _json_response(self, 403, {"ok": False, "error": "forbidden"})
                    return
                try:
                    from . import alerts as _alerts
                    results = _alerts.send_test()
                    _json_response(self, 200, {"ok": True, "results": results})
                except Exception as e:
                    _json_response(self, 500, {"ok": False, "error": str(e)})
                return

            if path in ("/api/pro/connect", "/api/pro/disconnect", "/api/pro/resend", "/api/pro/push", "/api/pro/rename"):
                # Pro account actions from the dashboard, backed by Firebase Auth. The
                # password is used ONLY here on localhost — to sign in to Firebase and to
                # derive the E2E key — never stored, never sent anywhere except Firebase
                # over TLS. CSRF guard (custom header a cross-site form can't set) + Host
                # allowlist (defense-in-depth vs DNS-rebinding).
                if self.headers.get("X-Burnmeter-Pro") != "1":
                    _json_response(self, 403, {"ok": False, "error": "forbidden"})
                    return
                if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost", "::1"):
                    _json_response(self, 403, {"ok": False, "error": "forbidden host"})
                    return
                sync_cache["data"] = None      # bust the devices cache so the UI refreshes
                status_cache["data"] = None
                if path == "/api/pro/disconnect":
                    _fb.logout()
                    _json_response(self, 200, {"ok": True})
                    return
                if path == "/api/pro/resend":
                    _json_response(self, 200, _fb.resend_verification())
                    return
                if path == "/api/pro/push":
                    # Push THIS device's snapshot to Firestore now, reusing cached reports.
                    # Encrypted client-side; Firestore holds ciphertext only. Within 5 min
                    # of the last push it is queued instead: the rules would refuse it.
                    cfg2 = _fb.load_config()
                    if not _fb.is_configured(cfg2):
                        _json_response(self, 400, {"ok": False, "error": "not signed in"})
                        return
                    res = autopush.push(cfg2, _sync_snapshot(cfg2), force=True)
                    _json_response(self, 200 if res.get("ok") or res.get("kind") == "wait" else 400, res)
                    return
                if path == "/api/pro/rename":
                    # Rename THIS device. Sets a user label (name_source='user' so the
                    # auto-IP migration never overwrites it) and re-pushes so the new name
                    # shows on every machine, or queues it if this device pushed in the
                    # last 5 min. Cross-device rename isn't here: a remote device
                    # re-stamps its own label on its next push.
                    try:
                        length = int(self.headers.get("Content-Length", 0) or 0)
                        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                    except Exception:
                        _json_response(self, 400, {"ok": False, "error": "bad request"})
                        return
                    label = (body.get("label") or "").strip()[:40]
                    if not label:
                        _json_response(self, 400, {"ok": False, "error": "name required"})
                        return
                    cfg3 = _fb.load_config()
                    if not _fb.is_configured(cfg3):
                        _json_response(self, 400, {"ok": False, "error": "not signed in"})
                        return
                    cfg3["label"] = label
                    cfg3["name_source"] = "user"
                    _fb.save_config(cfg3)
                    res = autopush.push(cfg3, _sync_snapshot(cfg3), force=True)
                    ok = bool(res.get("ok")) or res.get("kind") == "wait"   # saved; syncs when allowed
                    _json_response(self, 200 if ok else 400, {"ok": ok, "label": label,
                                                              "kind": res.get("kind"),
                                                              "error": res.get("error")})
                    return
                try:
                    length = int(self.headers.get("Content-Length", 0) or 0)
                    data = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                except Exception:
                    _json_response(self, 400, {"ok": False, "error": "bad request"})
                    return
                mode = (data.get("mode") or "login").strip()
                email = (data.get("email") or "").strip()
                password = data.get("password") or ""
                if not email or not password:
                    _json_response(self, 400, {"ok": False, "error": "email and password required"})
                    return
                try:
                    res = _fb.signup(email, password) if mode == "signup" else _fb.login(email, password)
                except Exception as e:
                    res = {"ok": False, "error": str(e)}
                _json_response(self, 200 if res.get("ok") else 400, res)
                return
            _json_response(self, 404, {"ok": False, "message": "not found"})

        def do_GET(self):
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            path = url.path
            if self._reject_foreign_host(path):
                return

            if path in ("/", "/index.html"):
                # Serve dashboard.html with the cache-bust token (?v=__BMVER__) set to
                # the running version → the browser ALWAYS re-fetches css/js after an
                # update (no more stale assets from a forgotten manual ?v bump).
                try:
                    html = (STATIC_DIR / "dashboard.html").read_text(encoding="utf-8").replace("__BMVER__", __version__)
                    body = html.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except Exception:
                    _file_response(self, STATIC_DIR / "dashboard.html", "text/html; charset=utf-8")
                return

            if path == "/static/dashboard.js":
                _file_response(self, STATIC_DIR / "dashboard.js", "application/javascript; charset=utf-8")
                return

            if path == "/static/chart.umd.js":
                _file_response(self, STATIC_DIR / "chart.umd.js", "application/javascript; charset=utf-8")
                return

            if path == "/static/dashboard.css":
                _file_response(self, STATIC_DIR / "dashboard.css", "text/css; charset=utf-8")
                return

            if path in ("/pricing", "/pricing.html", "/static/pricing.html"):
                _file_response(self, STATIC_DIR / "pricing.html", "text/html; charset=utf-8")
                return

            # Public landing/marketing sayfası — docs/index.html'i (web-deploy kaynağı) aynen serve eder.
            # Source checkout'ta çalışır; pip-install'da docs/ yoksa _file_response temiz 404 döner.
            if path in ("/landing", "/landing.html", "/home"):
                _file_response(self, LANDING_FILE, "text/html; charset=utf-8")
                return

            if path == "/api/health":
                _json_response(self, 200, {
                    "ok": True,
                    "version": __version__,
                    "token": _INSTANCE_TOKEN,
                    "projects_dir": str(cache.projects_dir),
                    "projects_dir_exists": cache.projects_dir.exists(),
                    "frozen": bool(getattr(sys, "frozen", False)),   # installed app, not pip
                    "update": dict(_UPDATE_STATE) or None,
                })
                return

            # Compact statusline — designed to be pulled by Claude Code's
            # `statusLine.command` and shown live in the prompt. Returns
            # plain text by default, JSON if ?format=json.
            if path == "/api/statusline":
                # Single source of truth: burnmeter/statusline.py (shared with the
                # `burnmeter statusline` CLI subcommand, so HTTP pull + terminal never drift).
                from .statusline import build_statusline, statusline_text
                src = (qs.get("source", ["claude"])[0] or "claude").lower()
                # Never waits on a first build: Claude Code runs the statusline every few
                # seconds, and each call held a server thread for the whole first read
                # (minutes on a fresh install). The CLI computes its own on a 503.
                report, _quick, _ = peek_for(src, None, wait_s=0)
                as_json = qs.get("format", [""])[0] == "json"
                if report is None and as_json:
                    _json_response(self, 503, {"warming": True, "source": src})
                    return
                if as_json:
                    _json_response(self, 200, build_statusline(report))
                    return
                body = (statusline_text(report) if report is not None
                        else "Burnmeter · reading your history…").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/report":
                force = qs.get("refresh", ["0"])[0] == "1"
                plan = (qs.get("plan", [None])[0] or None)
                _, source = pick_cache(qs)
                if force or qs.get("wait", ["0"])[0] == "1":
                    report = build_for(source, plan, force=force)
                else:
                    # The dashboard never waits on a first build (a fresh install reads
                    # its whole history: minutes). It gets the quick last-day report
                    # once that's built, or 202 and the progress for its loading screen.
                    # A restart shows the last run's report at once (_meta.stale) while
                    # it reads what changed.
                    report, interim, progress = peek_for(source, plan)
                    if report is None and interim is None:
                        _json_response(self, 202, {"warming": True, "source": source,
                                                   "version": __version__,
                                                   "progress": progress})
                        return
                    if report is None:
                        report = {**interim, "_meta": {**(interim.get("_meta") or {}),
                                                       "progress": progress}}
                report.setdefault("_meta", {})
                report["_meta"]["version"] = __version__
                report["_meta"]["served_at"] = time.time()
                # The dashboard polls this every 10 s: it carries the newest chats only,
                # with the count of all of them; /api/chats has the rest.
                sessions = report.get("by_session") or []
                report = {**report, "by_session": sessions[:POLL_SESSIONS],
                          "by_session_total": len(sessions)}
                _json_response(self, 200, report)
                return

            if path == "/api/chats":
                # Every chat of a source, for the Chats page's "Show all" and "Most $".
                _, source = pick_cache(qs)
                report, interim, _ = peek_for(source, None)   # never waits on a first build
                stale = bool(report is None and interim and (interim.get("_meta") or {}).get("stale"))
                _json_response(self, 200, {"source": source, "partial": report is None and not stale,
                                           "stale": stale,
                                           "by_session": (report or interim or {}).get("by_session") or []})
                return

            if path == "/api/alerts/config":
                # Alert destinations for the Alerts settings card. SECRETS MASKED: the SMTP
                # password is never sent back — only has_password so the UI can say "saved".
                if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost", "::1"):
                    _json_response(self, 403, {"error": "forbidden host"})
                    return
                try:
                    from . import alerts as _alerts
                    cfg = _alerts.load_config()
                    dests = dict(cfg.get("destinations") or {})
                    email = dict(dests.get("email") or {})
                    if email:
                        email["has_password"] = bool(email.pop("password", None))
                        dests["email"] = email
                    _json_response(self, 200, {"enabled": bool(cfg.get("enabled")),
                                               "sources": cfg.get("sources") or ["claude", "codex"],
                                               "destinations": dests})
                except Exception as e:
                    _json_response(self, 500, {"error": str(e)})
                return

            if path == "/api/pro/status":
                # Is this device signed in to Pro? Account metadata for the "Connect Pro"
                # panel — never the password or any decrypted usage.
                if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost", "::1"):
                    _json_response(self, 403, {"error": "forbidden host"})
                    return
                cfg = _fb.load_config()
                if not _fb.is_configured(cfg) or cfg.get("signed_out"):
                    # signed_out: Firebase ended the session (e.g. the password changed on
                    # another device); the panel asks to sign in again.
                    _json_response(self, 200, {"configured": False,
                                               "signed_out": cfg.get("signed_out"),
                                               "email": cfg.get("email")})
                    return
                out = {"configured": True, "email": cfg.get("email"),
                       "device_id": cfg.get("device_id"), "label": cfg.get("label")}
                # The dashboard asks on every refresh; ?fresh=1 is "I've verified".
                now = time.time()
                remote = status_cache["data"]
                if (remote is None or qs.get("fresh", ["0"])[0] == "1"
                        or now - status_cache["ts"] >= STATUS_TTL_S
                        or status_cache["uid"] != cfg.get("uid")):
                    remote = {}
                    try:
                        remote["verified"] = _fb.is_verified(cfg)
                        remote.update(_fb.account(cfg))   # plan, status
                    except Exception as e:
                        remote["error"] = str(e)
                        remote["error_kind"] = getattr(e, "kind", "error")
                    status_cache.update(data=remote, ts=now, uid=cfg.get("uid"))
                out.update(remote)
                if remote.get("plan") == "pro" and remote.get("status") == "active":
                    autopush.clear_backoff("plan")
                out["sync"] = autopush.state(cfg)   # last push, last failure, next attempt
                _json_response(self, 200, out)
                return

            if path == "/api/sync/devices":
                # Pro: remote-device snapshots, decrypted HERE (this local server holds the
                # E2E key) for the 127.0.0.1 UI. Firestore only ever holds ciphertext — E2E
                # intact. Cached for minutes: the dashboard asks every 30 s, and each pull
                # reads every device doc of the account.
                cfg = _fb.load_config()
                if not _fb.is_configured(cfg):
                    _json_response(self, 200, {"configured": False, "devices": []})
                    return
                now = time.time()
                cached = sync_cache["data"]
                ttl = SYNC_SLOW_TTL_S if (cached or {}).get("kind") in ("plan", "quota", "auth") else SYNC_PULL_TTL_S
                if (cached is not None and qs.get("fresh", ["0"])[0] != "1"
                        and now - sync_cache["ts"] < ttl):
                    _json_response(self, 200, cached)
                    return
                try:
                    data = {"configured": True, "this_device": cfg.get("device_id"),
                            "devices": _fb.pull(cfg)}
                except Exception as e:
                    data = {"configured": True, "error": str(e),
                            "kind": getattr(e, "kind", "error"), "devices": []}
                sync_cache["data"] = data
                sync_cache["ts"] = now
                _json_response(self, 200, data)
                return

            if path == "/api/records.csv":
                # Export endpoint (rare) — load transiently, not held in server RAM.
                # source-aware: ?source=codex → Codex kayıtları (yoksa default cache).
                src_cache, _ = pick_cache(qs)
                records, _, _, _ = src_cache._loader()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename=burnmeter_records.csv",
                )
                self.end_headers()
                cols = [
                    "timestamp", "session_id", "project_label", "git_branch",
                    "model", "input_tokens", "output_tokens",
                    "cache_creation_tokens", "cache_read_tokens",
                ]
                self.wfile.write((",".join(cols) + "\n").encode("utf-8"))
                for r in records:
                    row = [
                        r.timestamp.isoformat(),
                        r.session_id,
                        r.project_label,
                        r.git_branch,
                        r.model,
                        str(r.input_tokens),
                        str(r.output_tokens),
                        str(r.cache_creation_tokens),
                        str(r.cache_read_tokens),
                    ]
                    safe = [
                        '"' + c.replace('"', '""') + '"' if "," in c or '"' in c else c
                        for c in row
                    ]
                    self.wfile.write((",".join(safe) + "\n").encode("utf-8"))
                return

            self.send_error(404, "Not found")

    return Handler


def _open_browser_async(url: str, delay: float = 1.2) -> None:
    """Open `url` in the default browser after a short delay (lets the listener
    come up first). Daemon thread; failures are non-fatal. Shared by serve(),
    run_tray(), and the single-instance guard."""
    def _open():
        import webbrowser
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass
    threading.Thread(target=_open, daemon=True).start()


def _spawn_relaunch(host: str, port: int, open_browser: bool = True) -> bool:
    """Spawn a DETACHED helper that waits for THIS instance to exit, then starts a
    fresh Burnmeter (running the freshly-installed code). Returns True on spawn.
    open_browser=False when the dashboard initiated it (that tab reloads itself,
    so we don't pop a duplicate)."""
    import subprocess
    from ._proc import NO_WINDOW
    from . import desktop
    argv = [desktop._pythonw(sys.executable), "-m", "burnmeter", "_relaunch",
            "--host", str(host), "--port", str(port)]
    if not open_browser:
        argv.append("--no-browser")
    try:
        kw = {"close_fds": True, "cwd": str(Path.home())}
        if sys.platform == "win32":
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
            kw["creationflags"] = 0x00000008 | 0x00000200 | NO_WINDOW
        else:
            kw["start_new_session"] = True
        subprocess.Popen(argv, **kw)
        return True
    except Exception:
        return False


def _spawn_update(host: str, port: int, version: str = "") -> bool:
    """Spawn the DETACHED robust updater (`burnmeter _update`): it stops this server,
    reinstalls (package no longer in use), then relaunches. Survives this server
    exiting. Returns True on spawn."""
    import subprocess
    from ._proc import NO_WINDOW
    from . import desktop
    try:
        kw = {"close_fds": True, "cwd": str(Path.home())}
        if sys.platform == "win32":
            kw["creationflags"] = 0x00000008 | 0x00000200 | NO_WINDOW  # DETACHED|NEWGROUP|NO_WINDOW
        else:
            kw["start_new_session"] = True
        subprocess.Popen(
            [desktop._pythonw(sys.executable), "-m", "burnmeter", "_update",
             "--host", str(host), "--port", str(port), "--version", str(version or "")], **kw)
        return True
    except Exception:
        return False


def trigger_restart(host: str, port: int, open_browser: bool = True) -> None:
    """One-click-update restart: spawn the relauncher, then stop THIS instance so
    it exits and frees the port → the relauncher rebinds with the new code. Falls
    back to os._exit(0) if there's no clean restart hook (self-heal handles the
    leftover pidfile)."""
    if not _spawn_relaunch(host, port, open_browser=open_browser):
        return   # couldn't spawn the relauncher → do NOT kill ourselves (no dead server)
    hook = _RESTART_HOOK
    if hook is not None:
        try:
            hook()
            return
        except Exception:
            pass
    os._exit(0)


def _pid_alive(pid: int) -> bool:
    """Best-effort liveness. POSIX os.kill(pid, 0) is cheap+reliable; on Windows
    tasklist is flaky, so we don't gate the startup decision on it there — the
    HTTP /api/health probe is the authoritative signal (a process that answers is
    alive by definition)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return True   # advisory only — the health probe decides on Windows
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _already_running(host: str, port: int, open_browser: bool = False,
                     strict_port: bool = False) -> bool:
    """True iff THIS machine's Burnmeter (per the pidfile) is already serving.

    Identity-bound, not "any Burnmeter on that port": we require the recorded
    port to answer /api/health with a token that MATCHES the pidfile's token —
    defending against a reused PID, a foreign app squatting the port, and a
    different Burnmeter instance. If the pidfile exists but the probe fails
    (dead / foreign / nobody), we DELETE the stale pidfile so the next launch is
    clean and fast, and return False (caller binds fresh).

    strict_port (the auto-update RELAUNCH path): the user's open tab is pinned to
    the EXACT requested port, so a pidfile that names a DIFFERENT port is
    irrelevant — return False and let the caller rebind the requested port. The
    old default ("any Burnmeter the pidfile knows about is 'already running'")
    silently aborted the relaunch when the pidfile pointed elsewhere (e.g. a
    prior restart that landed on 7655, or a leftover test instance) → the user's
    tab on the original port then had nothing to reach ("couldn't reach the
    local server")."""
    import urllib.request
    pf = Path.home() / ".burnmeter" / "server.json"
    if not pf.exists():
        return False
    try:
        info = json.loads(pf.read_text(encoding="utf-8"))
        rport = int(info["port"])
        rhost = info.get("host", host)
        rtoken = info.get("token")
    except Exception:
        return False

    # Relaunch: a pidfile for some OTHER port must not block rebinding the port
    # the user's tab is pinned to. (Don't unlink it — it may be a legitimately
    # live, separate instance on a different port.)
    if strict_port and rport != port:
        return False

    probe_host = "127.0.0.1" if rhost in ("0.0.0.0", "") else rhost
    url = f"http://{probe_host}:{rport}"
    alive, rver = False, None
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=1.0) as r:
            data = json.loads(r.read().decode("utf-8"))
        if isinstance(data, dict):
            rver = data.get("version")
            alive = bool(data.get("ok") and rtoken and data.get("token") == rtoken)
    except Exception:
        alive = False

    if not alive:
        try:
            pf.unlink()           # self-heal: stale/foreign pidfile
        except Exception:
            pass
        return False

    if rver and rver != __version__:
        sys.stdout.write(
            f"  Note: a different Burnmeter (v{rver}) is already running on "
            f"{url}. Run `burnmeter stop` first if you want v{__version__}.\n")
    sys.stdout.write(f"\n  ➜  Burnmeter is already running:  {url}\n")
    sys.stdout.write("     Opening it in your browser…\n\n")
    sys.stdout.flush()
    if open_browser:
        _open_browser_async(url)
    return True


class _ServerHandle:
    """A bound (not-yet-serving) Burnmeter server plus its cleanup, so the
    console path (block on serve_forever) and the tray path (serve_forever on a
    daemon thread) share identical teardown. close() is idempotent —
    server_close() + pidfile unlink. start_warm() is separate so the tray can
    kick the cache pre-build AFTER serve_forever is actually accepting."""
    def __init__(self, server, host, port, url, pidfile, warm_paths):
        self.server = server
        self.host = host
        self.port = port
        self.url = url
        self._pidfile = pidfile
        self._warm_paths = warm_paths
        self._closed = False

    def start_warm(self) -> None:
        def _warm():
            import urllib.request
            time.sleep(1.0)
            for p in self._warm_paths:
                try:
                    # wait=1 blocks until the build is done, so the two sources are
                    # read one after the other, not at once.
                    urllib.request.urlopen(
                        f"http://{self.host}:{self.port}{p}", timeout=4 * 3600).read()
                except Exception:
                    pass
        threading.Thread(target=_warm, daemon=True).start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.server.server_close()
        except Exception:
            pass
        if self._pidfile:
            try:
                self._pidfile.unlink()
            except Exception:
                pass


def setup_server(host: str = "127.0.0.1", port: int = 7654,
                 projects_dir: Optional[Path] = None,
                 ttl_seconds: int = 15,
                 extra_roots: Optional[list[Path]] = None,
                 codex_dir: Optional[Path] = None,
                 codex_extra_roots: Optional[list[Path]] = None,
                 codex_since_days: int = 90,
                 reuse_addr: bool = False,
                 strict_port: bool = False) -> "_ServerHandle":
    """Build caches, bind the port (with fallback), write the pidfile (incl. a
    per-process instance token), log the reading paths. Returns a bound
    _ServerHandle. Does NOT serve_forever, open the browser, or start the warm
    thread — the caller drives those. Raises RuntimeError if no port binds.

    strict_port (auto-update RELAUNCH): bind ONLY the requested port — never fall
    back to port+1/ephemeral. The user's tab is pinned to the original port, so
    "landing on 7655" would strand it. The just-exited instance can leave the
    port briefly unavailable (still closing, or TIME_WAIT), so retry the SAME
    port for a few seconds instead of moving."""
    global _INSTANCE_TOKEN
    projects_dir = Path(projects_dir) if projects_dir else CLAUDE_PROJECTS_DIR
    # Claude now has a per-file cache (parser.py) → builds are fast (~5-8s warm,
    # only changed files re-read). A 30s floor keeps data fresh while staying
    # comfortably above the build time; bg stale-while-revalidate keeps it
    # non-blocking.
    cache = _Cache(
        projects_dir, ttl_seconds=max(ttl_seconds, 30), extra_roots=extra_roots,
        worker_config={
            "source": "claude",
            "projects_dir": str(projects_dir),
            "extra_roots": [str(r) for r in (extra_roots or [])],
        },
        quick_config={"since_hours": 24},
        cache_file=_parser._CLAUDE_CACHE_PATH,
        snapshot_file=_SNAPSHOT_DIR / "report-claude.json",
        held=HeldLogs(_SNAPSHOT_DIR / "slow-logs-claude.json"),
    )

    # burnmeter — second source. Codex sessions are huge (16GB+); the build
    # worker isolates that memory in a short-lived process. Longer TTL too.
    codex_root = Path(codex_dir) if codex_dir else CODEX_SESSIONS_DIR
    codex_cache = _Cache(
        codex_root,
        ttl_seconds=max(ttl_seconds, 120),   # ~30s build → bg-refresh, az churn
        extra_roots=codex_extra_roots,
        loader=lambda: load_codex_records(codex_root, extra_roots=codex_extra_roots, since_days=codex_since_days) + ([],),
        worker_config={
            "source": "codex",
            "codex_dir": str(codex_root),
            "codex_extra_roots": [str(r) for r in (codex_extra_roots or [])],
            "codex_since_days": codex_since_days,
        },
        quick_config={"codex_since_days": 1},
        cache_file=_codex_parser._CACHE_PATH,
        snapshot_file=_SNAPSHOT_DIR / "report-codex.json",
        held=HeldLogs(_SNAPSHOT_DIR / "slow-logs-codex.json"),
    )
    for c in (cache, codex_cache):
        c.held.start()

    if not projects_dir.exists():
        sys.stderr.write(
            f"[burnmeter] WARNING: {projects_dir} does not exist. "
            "The dashboard will load with empty data until Claude Code writes a session here.\n"
        )

    # Bind the requested port, falling back to the next free one — then an
    # ephemeral port — if it's already taken, so a busy 7654 never crashes the
    # user's first run. make_handler() is called once (it starts daemon threads);
    # only the bind is retried.
    class _Server(ThreadingHTTPServer):
        # On Windows SO_REUSEADDR lets a second bind silently SUCCEED on a port
        # another server already holds (port hijack) — disable reuse there so a
        # busy port raises and we fall back; keep it on POSIX (restart-friendly).
        # EXCEPT on a relaunch (reuse_addr=True): the previous instance just exited
        # and its port may be in TIME_WAIT, so we MUST allow reuse to rebind the
        # SAME port (otherwise the auto-update restart lands on 7655 and the user's
        # tab can't reach it).
        allow_reuse_address = reuse_addr or not sys.platform.startswith("win")
        # Daemonise per-request worker threads so an in-flight request — e.g. a
        # 20-minute cold codex build — never blocks Ctrl+C / tray Quit teardown.
        daemon_threads = True

    handler = make_handler(cache, codex_cache)
    server = None
    requested = port
    # Relaunch pins the exact port (no port-hopping); a fresh launch may hop to a
    # free neighbour so a busy 7654 never crashes the first run.
    candidates = [port] if strict_port else [port, *range(port + 1, port + 11), 0]
    attempts = 16 if strict_port else 1          # ~8s of 0.5s retries for TIME_WAIT
    for attempt in range(attempts):
        for cand in candidates:
            try:
                server = _Server((host, cand), handler)
                break
            except OSError:
                continue
        if server is not None:
            break
        if strict_port:                          # same port still settling — wait, retry
            time.sleep(0.5)
    if server is None:
        where = f"port {requested}" if strict_port else f"any free port near {requested}"
        raise RuntimeError(f"could not bind {where}")
    port = server.server_address[1]
    if port != requested:
        sys.stderr.write(f"[burnmeter] port {requested} was busy → using {port} instead\n")

    # Per-process token → /api/health echoes it → the single-instance guard can
    # recognise THIS exact instance (not merely "a" Burnmeter on the port).
    _INSTANCE_TOKEN = uuid.uuid4().hex
    _pidfile = Path.home() / ".burnmeter" / "server.json"
    try:
        _pidfile.parent.mkdir(parents=True, exist_ok=True)
        _pidfile.write_text(
            json.dumps({"pid": os.getpid(), "port": port, "host": host,
                        "token": _INSTANCE_TOKEN, "version": __version__}),
            encoding="utf-8")
    except Exception:
        _pidfile = None

    sys.stderr.write(f"[burnmeter] v{__version__} → http://{host}:{port}\n")
    sys.stderr.write(f"[burnmeter] reading (claude): {projects_dir}\n")
    sys.stderr.write(f"[burnmeter] reading (codex):  {codex_root} (exists={codex_root.exists()})\n")
    for er in (extra_roots or []):
        sys.stderr.write(f"[burnmeter] + claude extra: {er} (exists={er.exists()})\n")
    for er in (codex_extra_roots or []):
        sys.stderr.write(f"[burnmeter] + codex extra:  {er} (exists={er.exists()})\n")

    view_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = f"http://{view_host}:{port}"
    handle = _ServerHandle(server, host, port, url, _pidfile,
                           ("/api/report?wait=1", "/api/report?source=codex&wait=1"))
    # Normal interpreter exit also cleans up (does NOT run on SIGKILL/taskkill —
    # the guard's self-heal covers those).
    atexit.register(handle.close)
    return handle


def serve(host: str = "127.0.0.1", port: int = 7654,
          projects_dir: Optional[Path] = None,
          ttl_seconds: int = 15,
          extra_roots: Optional[list[Path]] = None,
          codex_dir: Optional[Path] = None,
          codex_extra_roots: Optional[list[Path]] = None,
          codex_since_days: int = 90,
          open_browser: bool = False, reuse_addr: bool = False) -> None:
    """Blocking console server (terminal / CI / power users). Always binds its
    OWN instance — no single-instance guard here, preserving the documented
    two-terminals-two-ports workflow. The tray path (run_tray) is the one that
    de-dupes via _already_running()."""
    try:
        h = setup_server(host, port, projects_dir, ttl_seconds, extra_roots,
                         codex_dir, codex_extra_roots, codex_since_days,
                         reuse_addr=reuse_addr, strict_port=reuse_addr)
    except RuntimeError as e:
        sys.stderr.write(f"[burnmeter] ERROR: {e}\n")
        return

    h.start_warm()
    # Console restart hook: shutdown() unblocks serve_forever → serve() returns and
    # the process exits (so a one-click update's relauncher can rebind the port).
    global _RESTART_HOOK
    _RESTART_HOOK = h.server.shutdown
    if open_browser:
        _open_browser_async(h.url)

    # A clear, clickable link in the terminal — most terminals linkify http://… .
    # Printed to stdout (not the [burnmeter] stderr log) so it stands out, and it
    # always shows the REAL bound port even when 7654 was busy and we fell back.
    opening = "  (opening in your browser…)" if open_browser else ""
    sys.stdout.write(f"\n  ➜  Burnmeter is running:  {h.url}{opening}\n")
    sys.stdout.write("     Leave this window open. Press Ctrl+C to stop (or run: burnmeter stop).\n")
    sys.stdout.write("     Tip: `burnmeter tray` runs it in the background — keeps going after you close this window.\n\n")
    sys.stdout.flush()

    try:
        h.server.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\n[burnmeter] shutting down\n")
    finally:
        h.close()


def main(argv=None):
    p = argparse.ArgumentParser(prog="burnmeter-serve")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=7654)
    p.add_argument("--projects-dir", default=str(CLAUDE_PROJECTS_DIR))
    p.add_argument("--extra-projects-dir", action="append", default=[],
                   help="ek JSONL dizinleri (örn. PC'den Syncthing'le mirror'lanmış "
                        "~/.claude/projects-pc/). Birden çok için flag'i tekrarla.")
    p.add_argument("--ttl", type=int, default=15,
                   help="seconds between JSONL re-scans (cache TTL)")
    args = p.parse_args(argv)
    extras = [Path(p).expanduser() for p in (args.extra_projects_dir or [])]
    serve(host=args.host, port=args.port,
          projects_dir=Path(args.projects_dir), ttl_seconds=args.ttl,
          extra_roots=extras)


if __name__ == "__main__":
    main()
