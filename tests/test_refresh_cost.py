"""A refresh must stay cheap: one `git log` per repository, rest between builds, and an
update that only this machine can start."""
from datetime import datetime, timedelta, timezone

import pytest

import burnmeter.analytics as an
import burnmeter.server as srv
from burnmeter.parser import UsageRecord


def _rec(folder, when, n=0):
    return UsageRecord(timestamp=when, session_id="s", project_dir=str(folder), project_label="p", git_branch="",
                       model="claude-opus-5-6", message_id=f"m{n}", input_tokens=1000, output_tokens=100,
                       cache_creation_tokens=0, cache_read_tokens=0)


def test_git_runs_once_per_repository_and_not_for_old_work(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    fresh, old = tmp_path / "fresh", tmp_path / "old"
    for repo in (fresh, old):
        (repo / ".git").mkdir(parents=True)
    a, b = fresh / "a", fresh / "b"
    a.mkdir(); b.mkdir()
    calls = []

    def fake_log(root, since_days):
        calls.append(root)
        return [{"sha": "abcdef1234", "timestamp": now - timedelta(minutes=5), "message": "x", "author": "me"}]

    monkeypatch.setattr(an, "_git_log", fake_log)
    recs = [_rec(a, now - timedelta(hours=1), 1), _rec(b, now - timedelta(hours=2), 2),
            _rec(old, now - timedelta(days=40), 3)]
    out = an.attribute_to_commits(recs, since_days=14)
    assert calls == [fresh], "one repository worked in lately: one git log"
    assert out["total_commits_matched"] == 2, "each folder still gets its own share of the commit"


def test_work_just_inside_the_look_back_is_still_attributed(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    (tmp_path / ".git").mkdir()
    commit = now - timedelta(days=14)
    monkeypatch.setattr(an, "_git_log", lambda *_: [
        {"sha": "a" * 40, "timestamp": commit, "message": "x", "author": "me"}])
    out = an.attribute_to_commits([_rec(tmp_path, commit - timedelta(hours=3, minutes=59))], since_days=14)
    assert out["total_commits_matched"] == 1


def test_a_slow_build_earns_a_longer_rest(tmp_path):
    cache = srv._Cache(projects_dir=tmp_path, ttl_seconds=30, loader=lambda: ([], {}, {}, []))
    assert cache._fresh_for() == 30
    cache._build_s = 2.0
    assert cache._fresh_for() == 30, "a small history keeps the 30 s refresh"
    cache._build_s = 60.0
    assert cache._fresh_for() == 90


@pytest.mark.parametrize("addr, ok", [
    ("127.0.0.1", True), ("127.8.8.8", True), ("::1", True), ("::ffff:127.0.0.1", True),
    ("192.168.1.20", False), ("::ffff:192.168.1.20", False), ("fe80::1%eth0", False), ("", False), ("nonsense", False),
])
def test_only_this_machine_counts_as_loopback(addr, ok):
    assert srv._is_loopback(addr) is ok


def _log_line(when, n, pad=0):
    import json
    return json.dumps({"type": "assistant", "timestamp": when.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "uuid": f"u{n}",
                       "sessionId": "s", "cwd": "/w", "requestId": f"r{n}", "pad": "x" * pad,
                       "message": {"id": f"m{n}", "role": "assistant", "model": "claude-opus-5-6",
                                   "usage": {"input_tokens": 1, "output_tokens": n + 1}}}) + "\n"


def test_the_last_day_is_read_from_the_end_of_a_long_log(tmp_path, monkeypatch):
    from burnmeter import parser
    monkeypatch.setattr(parser, "_TAIL_STEP", 4096)
    monkeypatch.setattr(parser, "_TAIL_PROBE", 1024)
    now = datetime.now(timezone.utc)
    log = tmp_path / "s.jsonl"
    old = [_log_line(now - timedelta(days=60, minutes=-i), i, 100) for i in range(400)]
    new = [_log_line(now - timedelta(hours=5, minutes=-i), 1000 + i, 100) for i in range(30)]
    log.write_text("".join(old + new), encoding="utf-8")
    since = now - timedelta(hours=24)
    cut = (since - timedelta(hours=14)).strftime("%Y-%m-%dT%H:%M:%S").encode()
    with log.open("rb") as fh:
        start = parser._recent_offset(fh, log.stat().st_size, cut)
        assert 0 < start < sum(map(len, old)), "starts inside the old part, not at the top"
        fh.seek(start - 1)
        assert fh.read(1) == b"\n", "and at the start of a line"
    recs, _, _, perr = parser.parse_claude_recent(log, "pc", since)
    assert [r.message_id for r in recs] == [f"m{1000 + i}" for i in range(30)] and perr == 0


def test_a_recent_line_longer_than_the_sample_is_not_skipped(tmp_path, monkeypatch):
    from burnmeter import parser
    monkeypatch.setattr(parser, "_TAIL_STEP", 2048)
    monkeypatch.setattr(parser, "_TAIL_PROBE", 512)
    now = datetime.now(timezone.utc)
    log = tmp_path / "s.jsonl"
    log.write_text("".join(_log_line(now - timedelta(days=9), i, 100) for i in range(50))
                   + _log_line(now - timedelta(hours=1), 900, 20_000)
                   + _log_line(now - timedelta(minutes=30), 901, 10), encoding="utf-8")
    recs, *_ = parser.parse_claude_recent(log, "pc", now - timedelta(hours=24))
    assert [r.message_id for r in recs] == ["m900", "m901"]


def test_chat_titles_are_read_once_across_processes(tmp_path, monkeypatch):
    import json
    import burnmeter.chat_titles as ct
    store = tmp_path / "store"
    store.mkdir()
    for i in range(3):
        (store / f"local_{i}.json").write_text(json.dumps({"cliSessionId": f"s{i}", "title": f"Chat {i}"}), encoding="utf-8")
    monkeypatch.setattr(ct, "_store_roots", lambda: [store])
    monkeypatch.setattr(ct, "_INDEX", tmp_path / "chat_titles.json")
    reads, loads = [], json.loads
    monkeypatch.setattr(ct.json, "loads", lambda s, *a, **k: (reads.append(s), loads(s, *a, **k))[1])

    def new_process():
        reads.clear()
        monkeypatch.setattr(ct, "_files", {})
        monkeypatch.setattr(ct, "_cache", {"ts": 0.0, "map": {}})
        return ct.load_chat_titles()

    assert new_process() == {"s0": "Chat 0", "s1": "Chat 1", "s2": "Chat 2"}
    assert new_process()["s1"] == "Chat 1" and len(reads) == 1, "only the index"
    (store / "local_1.json").write_text(json.dumps({"cliSessionId": "s1", "title": "Renamed chat"}), encoding="utf-8")
    assert new_process()["s1"] == "Renamed chat" and len(reads) == 2, "the index and the changed file"
    (tmp_path / "chat_titles.json").write_text("{broken", encoding="utf-8")
    assert new_process()["s1"] == "Renamed chat", "a damaged index costs a re-read, not the titles"


def test_the_first_title_read_is_short_and_the_next_one_completes_it(tmp_path, monkeypatch):
    import json
    import os
    import burnmeter.chat_titles as ct
    for i in range(3):
        f = tmp_path / f"local_{i}.json"
        f.write_text(json.dumps({"cliSessionId": f"s{i}", "title": f"Chat {i}"}), encoding="utf-8")
        os.utime(f, (1_700_000_000 + i, 1_700_000_000 + i))
    monkeypatch.setattr(ct, "_store_roots", lambda: [tmp_path])
    monkeypatch.setattr(ct, "_INDEX", tmp_path / "index.json")
    monkeypatch.setattr(ct, "_files", {})
    monkeypatch.setattr(ct, "_cache", {"ts": 0.0, "map": {}})
    ticks = iter([0.0, 0.0, 9.9])                    # start, before the newest file, before the next one
    monkeypatch.setattr(ct.time, "monotonic", lambda: next(ticks))
    assert ct.load_chat_titles() == {"s2": "Chat 2"}, "the newest chat first, then out of time"
    monkeypatch.setattr(ct, "_cache", {"ts": 0.0, "map": {}})
    assert len(ct.load_chat_titles()) == 3
