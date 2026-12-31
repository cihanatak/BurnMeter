"""End-to-end test for Burnmeter Pro sync: E2E crypto + self-host relay + Pro-gate.

Requires the [sync] extra (cryptography). Skipped if not installed.
"""
import base64
import json
import os
import socket
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("cryptography")  # [sync] extra; skip cleanly if absent

import burnmeter.sync as sync          # noqa: E402
from burnmeter import sync_relay        # noqa: E402


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _start_relay(storage, free_tokens=""):
    os.environ["BURNMETER_RELAY_FREE_TOKENS"] = free_tokens
    port = _free_port()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), sync_relay.make_handler(Path(storage)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    time.sleep(0.05)
    return httpd, f"http://127.0.0.1:{port}"


def _cfg(relay_url, token="acct-token-xyz", password="correct horse battery", email="a@b.com"):
    # enc_key is now derived from email+password (zero-knowledge); no passphrase field
    return {"relay_url": relay_url, "account_token": token,
            "enc_key": sync.derive_enc_key(email, password).decode("ascii"),
            "device_id": "devAAA", "label": "MacBook"}


def test_crypto_roundtrip_and_ciphertext():
    cfg = _cfg("http://x")
    snap = {"v": 1, "device_id": "devAAA", "sources": {"claude": {"month_so_far": 4242.5}}}
    blob = sync.encrypt_snapshot(snap, cfg)
    # relay/disk must hold CIPHERTEXT — the plaintext value must not appear
    assert b"4242.5" not in blob
    assert sync.decrypt_snapshot(blob, cfg) == snap


def test_wrong_password_cannot_decrypt():
    snap = {"v": 1, "sources": {}}
    blob = sync.encrypt_snapshot(snap, _cfg("http://x", password="right one"))
    with pytest.raises(Exception):
        sync.decrypt_snapshot(blob, _cfg("http://x", password="WRONG one"))


def test_relay_push_pull_roundtrip_and_zero_knowledge():
    with tempfile.TemporaryDirectory() as storage:
        httpd, url = _start_relay(storage)
        try:
            cfg = _cfg(url)
            snap = {"v": 1, "device_id": cfg["device_id"], "label": "MacBook",
                    "sources": {"claude": {"month_so_far": 777123.4567, "record_count": 9}}}
            blob = sync.encrypt_snapshot(snap, cfg)
            status, _ = sync._req(cfg, "PUT", "/v1/snap/" + cfg["device_id"], body=blob)
            assert status == 201

            # zero-knowledge: the relay's on-disk blob is ciphertext (no plaintext value)
            stored = list(Path(storage).rglob("*.json"))
            assert stored, "relay stored nothing"
            raw = stored[0].read_text()
            assert "777123.4567" not in raw and "MacBook" not in raw   # "777" alone turns up in timestamps

            # pull → decrypt → identical snapshot
            devs = sync.pull(cfg)
            assert len(devs) == 1
            assert devs[0]["sources"]["claude"]["month_so_far"] == 777123.4567
            assert devs[0]["label"] == "MacBook"
        finally:
            httpd.shutdown()


def test_pro_gate_blocks_free_token():
    with tempfile.TemporaryDirectory() as storage:
        cfg = _cfg("http://x", token="free-tok-1")
        httpd, url = _start_relay(storage, free_tokens="free-tok-1")
        cfg["relay_url"] = url
        try:
            blob = sync.encrypt_snapshot({"v": 1, "sources": {}}, cfg)
            import urllib.error
            with pytest.raises(urllib.error.HTTPError) as ei:
                sync._req(cfg, "PUT", "/v1/snap/" + cfg["device_id"], body=blob)
            assert ei.value.code == 402   # Pro required
        finally:
            httpd.shutdown()


def test_device_snapshot_shape_no_logs():
    # empty dirs → no sources, but a well-formed snapshot (no crash)
    with tempfile.TemporaryDirectory() as d:
        cfg = _cfg("http://x")
        snap = sync.build_device_snapshot(cfg, Path(d), None)
        assert snap["device_id"] == "devAAA"
        assert "sources" in snap and isinstance(snap["sources"], dict)
        assert snap["v"] == sync.SNAPSHOT_VERSION


def test_snapshot_recent_tail_bounded_and_metadata_only():
    # A report with MANY recent turns + heavy fields → the snapshot must carry only a
    # BOUNDED, METADATA-ONLY tail (no message bodies / tool output). This is what makes
    # cross-device recent activity possible WITHOUT mirroring raw logs (the 34GB problem).
    report = {
        "record_count": 5000,
        "recent_turns": [
            {"timestamp": f"2026-06-01T00:{i // 60:02d}:{i % 60:02d}Z",
             "project_label": "G:\\Tomo", "model": "gpt-5.5",
             "total_tokens": 1234, "cost_usd": 0.5,
             "raw": "X" * 5000, "content": "secret message body"}   # must NOT leak
            for i in range(60)
        ],
    }
    s = sync._summarize(report)
    assert isinstance(s.get("recent"), list)
    assert len(s["recent"]) == sync.SNAPSHOT_RECENT_MAX == 25                 # bounded
    assert set(s["recent"][0]) == {"ts", "project", "project_dir", "chat", "model", "tokens", "cost"}  # metadata only
    dump = repr(s["recent"])
    assert "secret message body" not in dump and "XXXX" not in dump          # no raw content
    assert len(repr(s)) < 8000                                               # whole summary stays tiny
