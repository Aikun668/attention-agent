from __future__ import annotations

from attn import live, paths
from attn.collect import PollResult
from attn.foreground import Sample
from attn.segments import Match


def test_files_live_under_attn_home():
    assert live.live_dir() == paths.attn_home() / "live"
    assert live.sample_file().parent == live.collect_file().parent == live.live_dir()


def test_short_title_only_for_watched_apps():
    assert live.short_title("chrome.exe", "secret bank") is None
    assert live.short_title("WindowsTerminal.exe", "  ✳ Fix  ") == "✳ Fix"
    t = live.short_title("Code.exe", "x" * 100)
    assert len(t) == live.TITLE_MAX and t.endswith("…")
    assert live.short_title("Codex.exe", "") is None


def test_sample_snapshot_roundtrip():
    s = Sample(1000, "WindowsTerminal.exe", "✳ Fix login", 2.5)
    m = Match("engaged", s.app, "s1", 7, "session")
    snap = live.sample_snapshot(1000, s, m, paused=False, idle_threshold_s=300)
    live.publish_sample(snap)
    got = live.read_sample()
    assert got == snap
    assert got["title"] == "✳ Fix login" and got["project_id"] == 7 and got["idle_s"] == 2.5
    assert got["idle_threshold_s"] == 300 and got["match_level"] == "session"


def test_paused_snapshot_has_no_sample():
    snap = live.sample_snapshot(5, None, None, paused=True, idle_threshold_s=300)
    assert snap["paused"] and snap["app"] is None and snap["kind"] is None and snap["ts"] == 5


def test_outside_app_title_never_written():
    s = Sample(1, "chrome.exe", "private-thing", 0)
    live.publish_sample(live.sample_snapshot(1, s, Match("outside", "chrome.exe"), False, 300))
    assert "private-thing" not in live.sample_file().read_text(encoding="utf-8")


def test_read_missing_or_broken():
    assert live.read_sample() is None and live.read_collect() is None
    live.live_dir().mkdir(parents=True, exist_ok=True)
    live.sample_file().write_text("{", encoding="utf-8")
    assert live.read_sample() is None
    live.sample_file().write_text("[1]", encoding="utf-8")
    assert live.read_sample() is None


def test_write_failure_is_swallowed(monkeypatch):
    def boom(*_a, **_k):
        raise OSError("locked")

    monkeypatch.setattr(live.os, "replace", boom)
    live.publish_sample({"ts": 1})
    assert live.read_sample() is None
    assert not list(live.live_dir().glob("*.tmp"))


def test_collector_stats():
    st = live.CollectorStats(started_at=100)
    st.record(200, PollResult(2, 0, 1, 0, 0))
    st.record(300, PollResult(0, 0, 0, 0, 0))
    snap = st.snapshot(300, paused=False)
    assert snap["sources"]["hooks"] == {"last_poll_at": 300, "last_event_at": 200, "events": 2}
    assert snap["sources"]["transcripts"] == {"last_poll_at": 300, "last_event_at": None, "events": 0}
    assert snap["sources"]["codex"]["events"] == 1
    assert snap["started_at"] == 100 and snap["ts"] == 300 and snap["paused"] is False
    live.publish_collect(snap)
    assert live.read_collect() == snap


def test_collector_stats_before_any_poll():
    snap = live.CollectorStats(started_at=1).snapshot(2, paused=True)
    assert snap["paused"] is True
    assert all(v == {"last_poll_at": None, "last_event_at": None, "events": 0}
               for v in snap["sources"].values())
