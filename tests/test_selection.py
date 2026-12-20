"""Whole path from local, read-only signals to the foreground and running views."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from attn import daemon, foreground, live, metrics, resolver, segments, store
from attn.api.hub import StateHub
from attn.api.server import Api
from attn.codex_state import DesktopRoute, desktop_route
from attn.foreground import FakeSampler, Sample
from attn.ingest import Ingest
from attn.rules.engine import Engine

A = "00000001-1234-4321-89ab-000000000001"
B = "00000002-1234-4321-89ab-000000000002"
START = 1_800_000_000_000


def settings(root, *values):
    path = root / ".codex-global-state.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS settings (scope TEXT, key TEXT, value TEXT, "
                   "PRIMARY KEY(scope, key)) WITHOUT ROWID")
        db.execute("DELETE FROM settings")
        db.executemany("INSERT INTO settings VALUES (?, 'desktop-last-route-v1', ?)", enumerate(values))
        db.execute("INSERT INTO settings VALUES (0,'thread-user-activity-times-v1','not a route')")
    return path


def test_desktop_identity_is_package_specific():
    assert foreground.is_codex_desktop(r"C:\programs\Codex.exe")
    assert foreground.is_codex_desktop(r"D:\WindowsApps\OpenAI.Codex_26.1215_x64__pkg\app\ChatGPT.exe")
    assert not foreground.is_codex_desktop(r"C:\WindowsApps\OpenAI.ChatGPT_1.0\app\ChatGPT.exe")
    assert not foreground.is_codex_desktop("ChatGPT.exe")


def test_route_follows_only_selection_without_writing_or_caching(tmp_path):
    assert desktop_route(tmp_path).source == "route_unavailable"
    assert not list(tmp_path.iterdir())
    for sid in (A, B, A):
        path = settings(tmp_path, json.dumps("/local/" + sid))
        stamp = path.stat().st_mtime_ns
        assert desktop_route(tmp_path) == DesktopRoute("codex_route", sid)
        assert path.stat().st_mtime_ns == stamp and list(tmp_path.iterdir()) == [path]
    settings(tmp_path)
    assert desktop_route(tmp_path).session_id is None
    settings(tmp_path, json.dumps("/local/" + A), json.dumps("/local/" + B))
    assert desktop_route(tmp_path) == DesktopRoute("route_ambiguous")


def test_sidebar_switches_follow_route_not_sidebar_location(tmp_path):
    row = {"sidebarThreadLocationId": "unified-project:00000003-1234-4321-89ab-000000000003"}
    for value, expected in [
        ("/local/" + A, A),
        ({"route": "/local/" + B, "row": row}, B),
        ({"route": "/local/" + A, "row": row}, A),
        ({"route": "/chat/" + B, "row": row}, None),
        ({"route": {"route": "/local/" + A}, "row": row}, None),
        ({"row": {"route": "/local/" + A}}, None),
        ("/local/" + B, B),
    ]:
        settings(tmp_path, json.dumps(value))
        assert desktop_route(tmp_path).session_id == expected


@pytest.mark.parametrize("raw", ['"/"', '"/local/not-a-uuid"', '"https://x/local/' + A + '"',
                                 '"/chat/' + A + '"', '"/local/' + A + '/files"', "{}", "broken", None])
def test_invalid_or_nonlocal_route_is_not_a_chat(tmp_path, raw):
    settings(tmp_path, raw)
    assert desktop_route(tmp_path).session_id is None


def test_locked_or_corrupt_route_does_not_block_sampling(tmp_path):
    path = settings(tmp_path, json.dumps("/local/" + A))
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN EXCLUSIVE")
        assert desktop_route(tmp_path) == DesktopRoute("route_unavailable")
    path.write_bytes(b"corrupt")
    assert desktop_route(tmp_path) == DesktopRoute("route_unavailable")


def codex(ts, sid):
    route = DesktopRoute("codex_route", sid) if sid else DesktopRoute("no_local_thread")
    return Sample(ts, "ChatGPT.exe", "ChatGPT", 0, route)


def test_old_uncollected_thread_can_be_viewed_without_a_turn(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(resolver, "git_repo_root", lambda cwd: None)
    with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads(id, name, cwd, thread_source, preview)")
        db.execute("INSERT INTO threads VALUES (?,?,?,'user','PRIVATE')", (A, "Old thread", str(tmp_path)))
        db.execute("INSERT INTO threads VALUES (?,?,?,'subagent','PRIVATE')", (B, "No", str(tmp_path)))
    m = segments.Matcher(conn, codex_dir=tmp_path)
    selected = m.match(codex(START, A))
    assert selected.session_id == A and selected.project_id is not None
    assert m.match(codex(START + 1000, B)).session_id is None
    assert [tuple(r) for r in conn.execute("SELECT id,title FROM sessions")] == [(A, "Old thread")]
    assert conn.execute("SELECT count(*) FROM agent_turns").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM user_messages").fetchone()[0] == 0


def test_switch_without_sending_and_run_in_background(tmp_path, monkeypatch):
    """10s A1 -> 3s A2 -> 60s Claude B1 -> A1; no user messages during the test."""
    monkeypatch.setattr(resolver, "git_repo_root", lambda cwd: None)
    path = tmp_path / "test.db"
    p, q = tmp_path / "Alpha", tmp_path / "Beta"
    p.mkdir()
    q.mkdir()
    with closing(store.connect(path)) as db:
        ing = Ingest(db)
        ing.touch("codex", A, START - 10000, str(p), "Road")
        ing.touch("codex", B, START - 10000, str(p), "Tree")
        ing.touch("claude", "c", START - 10000, str(q), "Translate")
        ing.prompt("codex", A, START - 8000)
        ing.prompt("claude", "c", START - 7000)
        clock = [START]
        hub = StateHub()
        engine = Engine(db)
        api = Api(hub, path, clock=lambda: clock[0])
        samples = []
        for i in range(75):
            ts = START + i * 1000
            if 13 <= i < 73:
                samples.append(Sample(ts, "WindowsTerminal.exe", "◐ Translate", 0))
            else:
                samples.append(codex(ts, B if 10 <= i < 13 else A))
        samples.append(codex(START + 75000, None))
        worker = daemon.SamplerWorker(db, FakeSampler(samples))
        for i, sample in enumerate(samples):
            clock[0] = sample.ts
            if i == 72:
                ing.turn_end("claude", "c", sample.ts, "complete")
            worker.tick(False, sample.ts)
            hub.publish(engine.tick(sample.ts))
            state = api.snapshot()
            fg = state["foreground"]
            if i == 10:
                assert (fg["tool"], fg["label"], fg["project"]) == ("codex", "Tree", "Alpha")
                assert fg["running"] is False
                assert {r["session_id"] for r in state["lines"] if r["running"]} == {A, "c"}
            if i == 13:
                assert (fg["tool"], fg["project"], fg["running"]) == ("claude", "Beta", True)
            if i == 72:
                assert fg["running"] is False
            if i == 73:
                assert (fg["session_id"], fg["running"], state["counts"]["running"]) == (A, True, 1)
                assert [(v["label"], v["ended_at"] - v["started_at"]) for v in state["recent_focus"]] == [
                    ("Translate", 60_000), ("Tree", 3_000), ("Road", 10_000)]
            if i == 75:
                assert fg["session_id"] is fg["project"] is fg["running"] is None
                assert fg["source"] == "no_local_thread"
        worker.close(START + 76_000)
        facts = metrics.load_window(db, START, START + 76_000)
        result = metrics.compute(facts)
        assert (result.same_switches, result.cross_switches) == (1, 2)
        assert db.execute("SELECT COUNT(*) FROM user_messages").fetchone()[0] == 0
        clock[0] += 6000
        assert api.snapshot()["foreground"] is None


def test_idle_keeps_visible_selection_but_does_not_credit_time(conn):
    Ingest(conn).touch("claude", "c", START, title="Visible")
    w = daemon.SamplerWorker(conn, FakeSampler([Sample(START, "WindowsTerminal.exe", "✳ Visible", 900)]))
    w.tick(False, START)
    fg = live.read_sample()
    assert fg["kind"] == "idle" and fg["session_id"] == "c"
    w.tick(True, START + 1000)
    assert live.read_sample()["session_id"] is None
    assert tuple(conn.execute("SELECT kind,session_id FROM focus_segments").fetchone()) == ("idle", None)


def test_failed_selection_never_credits_latest_prompt(conn, tmp_path):
    Ingest(conn).prompt("codex", A, START)
    matcher = segments.Matcher(conn, codex_dir=tmp_path)
    assert matcher.match(codex(START, B)).source == "unknown_thread"
    assert matcher.match(codex(START, None)).session_id is None
    Ingest(conn).touch("codex", B, START + 1000)
    assert matcher.match(codex(START + 1000, B)).session_id == B


@pytest.mark.parametrize("confirmed", [A, B])
def test_reentering_codex_does_not_record_a_stale_route(conn, confirmed):
    for sid in (A, B):
        Ingest(conn).touch("codex", sid, START)
    samples = [codex(START, A), Sample(START + 1000, "notepad.exe", "notes", 0),
               codex(START + 2000, A), codex(START + 3000, confirmed)]
    w = daemon.SamplerWorker(conn, FakeSampler(samples))
    for i, sample in enumerate(samples):
        w.tick(False, sample.ts)
        if i == 2:
            assert live.read_sample()["source"] == "route_checking"
            assert live.read_sample()["session_id"] is None
    assert live.read_sample()["session_id"] == confirmed
    w.close(START + 4000)
    visits = [tuple(r) for r in conn.execute(
        "SELECT session_id, started_at FROM focus_segments WHERE session_id IS NOT NULL ORDER BY started_at")]
    assert visits == [(A, START), (confirmed, START + (2000 if confirmed == A else 3000))]
