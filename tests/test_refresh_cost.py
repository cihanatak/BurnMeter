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
