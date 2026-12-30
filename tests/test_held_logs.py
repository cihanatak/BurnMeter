"""Logs a virus scanner holds up at every open are opened once and handed to each worker."""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import burnmeter.held_logs as hl
import burnmeter.server as srv
from burnmeter import codex_parser, parser
from burnmeter._proc import pass_handles


def _line(n, when=None):
    when = when or datetime.now(timezone.utc) - timedelta(minutes=5)
    return json.dumps({"type": "assistant", "timestamp": when.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "uuid": f"u{n}",
                       "sessionId": "s", "cwd": "/w", "message": {"id": f"m{n}", "role": "assistant",
                       "model": "claude-opus-5-6", "usage": {"input_tokens": 1, "output_tokens": n + 1}}}) + "\n"


def _wait(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end and not cond():
        time.sleep(0.01)
    assert cond()


def test_a_child_reads_new_lines_through_a_handle_opened_before_them(tmp_path):
    log = tmp_path / "chat.jsonl"
    log.write_text("one\n", encoding="utf-8")
    held = hl.HeldLogs()
    held.add([str(log)])
    _wait(lambda: held.for_worker()[0])
    with log.open("a", encoding="utf-8") as f:
        f.write("two\n")
    handles, not_ready = held.for_worker()
    assert list(handles) == [str(log)] and not_ready == []
    code = ("import sys; from burnmeter.held_logs import reader; "
            "sys.stdout.write(reader(int(sys.argv[1]), sys.argv[2]).read().decode())")
    for _ in range(2):                       # every worker starts at the top, whatever the last one read
        out = subprocess.run([sys.executable, "-c", code, str(handles[str(log)]), str(log)], capture_output=True,
                             text=True, cwd=Path(__file__).parent.parent, **pass_handles(handles.values()))
        assert out.stdout.split() == ["one", "two"], out.stderr
    held.close()


def test_a_held_log_can_still_be_renamed_and_deleted(tmp_path):
    log = tmp_path / "chat.jsonl"
    log.write_text("x\n", encoding="utf-8")
    held = hl.HeldLogs()
    held.add([str(log)])
    _wait(lambda: held.for_worker()[0])
    log.rename(tmp_path / "moved.jsonl")
    (tmp_path / "moved.jsonl").unlink()
    assert held.for_worker() == ({}, []), "and it is let go"


def test_a_log_that_was_replaced_is_not_read_through_the_old_handle(tmp_path):
    log = tmp_path / "chat.jsonl"
    log.write_text("old\n", encoding="utf-8")
    fh = hl.open_shared(log)
    log.rename(tmp_path / "old.jsonl")
    log.write_text("new\n", encoding="utf-8")
    dup = os.dup(fh.fileno())
    assert hl.reader(dup if sys.platform != "win32" else __import__("msvcrt").get_osfhandle(dup), log) is None
    fh.close()


def test_while_a_log_is_being_opened_its_chat_shows_as_last_read(tmp_path, monkeypatch):
    monkeypatch.setattr(parser, "_CLAUDE_CACHE_PATH", tmp_path / "cache.json")
    logs = tmp_path / "projects" / "p"
    logs.mkdir(parents=True)
    slow, other = logs / "slow.jsonl", logs / "other.jsonl"
    slow.write_text(_line(1), encoding="utf-8")
    other.write_text(_line(2), encoding="utf-8")
    parser.load_records(tmp_path / "projects")
    for f, n in ((slow, 3), (other, 4)):
        with f.open("a", encoding="utf-8") as fh:
            fh.write(_line(n))
    recs, stats, *_ = parser.load_records(tmp_path / "projects", held={"handles": {}, "not_ready": [str(slow)]})
    assert sorted(r.message_id for r in recs) == ["m1", "m2", "m4"], "the other chat is fresh"
    assert stats["waiting_logs"] == 1
    recs, stats, *_ = parser.load_records(tmp_path / "projects")
    assert sorted(r.message_id for r in recs) == ["m1", "m2", "m3", "m4"], "and nothing is lost afterwards"
    assert stats["waiting_logs"] == 0


def test_a_log_never_read_before_is_waited_for(tmp_path, monkeypatch):
    monkeypatch.setattr(parser, "_CLAUDE_CACHE_PATH", tmp_path / "cache.json")
    logs = tmp_path / "projects" / "p"
    logs.mkdir(parents=True)
    (logs / "new.jsonl").write_text(_line(1), encoding="utf-8")
    recs, stats, *_ = parser.load_records(tmp_path / "projects", held={"not_ready": [str(logs / "new.jsonl")]})
    assert len(recs) == 1 and stats["waiting_logs"] == 0


def test_only_an_open_that_was_held_up_is_named_slow(tmp_path, monkeypatch):
    log = tmp_path / "a.jsonl"
    log.write_text("x\n", encoding="utf-8")
    ticks = iter([0.0, 0.2, 10.0, 104.0])
    monkeypatch.setattr(hl.time, "monotonic", lambda: next(ticks))
    access = hl.LogAccess()
    access.open(log).close()
    assert access.slow == []
    access.open(log).close()
    assert access.slow == [str(log)]


def test_slow_logs_are_opened_once_and_remembered_for_the_next_launch(tmp_path):
    log = tmp_path / "chat.jsonl"
    log.write_text("x\n", encoding="utf-8")
    go, calls, names = threading.Event(), [], tmp_path / "names.json"

    def opener(path):
        calls.append(path)
        go.wait(10)
        return hl.open_shared(path)

    held = hl.HeldLogs(names, opener)
    held.add([str(log)])
    held.add([str(log)])
    assert held.for_worker() == ({}, [str(log)]), "workers are told not to wait on it"
    go.set()
    _wait(lambda: held.for_worker()[0])
    held.add([str(log)])
    assert calls == [str(log)]
    _wait(lambda: names.exists())
    held.close()
    again = hl.HeldLogs(names)
    again.start()
    _wait(lambda: again.for_worker()[0])
    again.close()


def test_an_idle_log_is_let_go(tmp_path):
    log = tmp_path / "chat.jsonl"
    log.write_text("x\n", encoding="utf-8")
    held = hl.HeldLogs()
    held.add([str(log)])
    _wait(lambda: held.for_worker()[0])
    os.utime(log, (time.time() - 7 * 3600,) * 2)
    assert held.for_worker() == ({}, [])


@pytest.mark.parametrize("source", ["claude", "codex"])
def test_a_real_worker_reads_a_held_log(tmp_path, source):
    if source == "claude":
        root = tmp_path / "projects"
        log = root / "p" / "chat.jsonl"
        lines, cfg = [_line(1), _line(2)], {"source": "claude", "projects_dir": str(root)}
    else:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        root = tmp_path / "sessions"
        log = root / "2026" / "12" / "31" / "rollout-2026-12-31T00-00-00-abc.jsonl"
        lines = [json.dumps({"type": "event_msg", "timestamp": now, "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": n, "cached_input_tokens": 0, "output_tokens": n}}}}) + "\n" for n in (5, 6)]
        cfg = {"source": "codex", "codex_dir": str(root)}
    log.parent.mkdir(parents=True)
    log.write_text(lines[0], encoding="utf-8")
    cache = srv._Cache(projects_dir=root, ttl_seconds=30, worker_config=cfg, held=hl.HeldLogs())
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "CODEX_HOME": str(tmp_path / "cx"),
           "PYTHONPATH": str(Path(__file__).parent.parent)}
    (tmp_path / "cx").mkdir()
    old = os.environ.copy()
    os.environ.update(env)
    try:
        cache.held.add([str(log)])
        _wait(lambda: cache.held.for_worker()[0])
        assert cache._run_worker()["record_count"] == 1
        with log.open("a", encoding="utf-8") as f:
            f.write(lines[1])
        report = cache._run_worker()
        assert report["record_count"] == 2
        assert "slow_logs" not in report["_meta"], "folder names stay out of the page's report"
    finally:
        os.environ.clear()
        os.environ.update(old)
        cache.held.close()
