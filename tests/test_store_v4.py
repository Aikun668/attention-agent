"""Schema v4 (M1): user_messages, agent_turns.output_chars, project_events, alerts, mute."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from attn import control, store


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _session(conn: sqlite3.Connection, sid: str = "s1") -> None:
    with conn:
        conn.execute("INSERT INTO sessions (id, tool, started_at, last_seen_at) VALUES (?, 'claude', 0, 0)",
                     (sid,))


def test_schema_version_is_4() -> None:
    assert store.SCHEMA_VERSION >= 4


def test_new_tables_and_columns(conn: sqlite3.Connection) -> None:
    assert {"id", "session_id", "ts", "text", "chars", "ext_id"} <= _columns(conn, "user_messages")
    assert "output_chars" in _columns(conn, "agent_turns")
    assert {"id", "project_id", "ts", "kind", "summary", "ext_id"} <= _columns(conn, "project_events")
    assert {"id", "ts", "level", "kind", "text", "session_ids", "user_action"} <= _columns(conn, "alerts")
    assert {"id", "until_ts"} <= _columns(conn, "mute")


def test_user_message_unique_per_session_and_ts(conn: sqlite3.Connection) -> None:
    _session(conn)
    with conn:
        conn.execute("INSERT INTO user_messages (session_id, ts, text, chars) VALUES ('s1', 1, 'a', 1)")
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("INSERT INTO user_messages (session_id, ts, text, chars) VALUES ('s1', 1, 'b', 1)")


def test_project_event_kind_checked(conn: sqlite3.Connection) -> None:
    p = store.create_project(conn, "p")
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("INSERT INTO project_events (project_id, ts, kind) VALUES (?, 1, 'other')", (p.id,))


def test_alert_defaults_and_checks(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("INSERT INTO alerts (ts, level, kind, text) VALUES (1, 2, 'quick_reply', 't')")
    row = conn.execute("SELECT user_action, session_ids FROM alerts").fetchone()
    assert row["user_action"] == "none"
    assert row["session_ids"] == "[]"
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("INSERT INTO alerts (ts, level, kind, text) VALUES (1, 4, 'x', 't')")
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("INSERT INTO alerts (ts, level, kind, text, user_action) VALUES (1, 1, 'x', 't', 'zzz')")


def test_mute_single_row(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("INSERT INTO mute (id, until_ts) VALUES (1, 5)")
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("INSERT INTO mute (id, until_ts) VALUES (2, 5)")


def test_upgrade_from_v3_keeps_turns(tmp_path: Path) -> None:
    db = tmp_path / "v3.db"
    c = store.connect(db)
    _session(c)
    with c:
        c.execute("INSERT INTO agent_turns (session_id, started_at) VALUES ('s1', 10)")
        for t in ("user_messages", "project_events", "alerts", "mute"):
            c.execute(f"DROP TABLE {t}")
    # rebuild agent_turns without output_chars to look like v3
    c.execute("PRAGMA foreign_keys = OFF")
    with c:
        c.execute("CREATE TABLE t3 AS SELECT id, session_id, started_at, ended_at, end_reason, ext_id FROM agent_turns")
        c.execute("DROP TABLE agent_turns")
        c.execute("ALTER TABLE t3 RENAME TO agent_turns")
    c.execute("PRAGMA user_version = 3")
    c.close()
    c = store.connect(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    assert "output_chars" in _columns(c, "agent_turns")
    assert c.execute("SELECT started_at FROM agent_turns").fetchone()[0] == 10
    assert "user_messages" in {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
    c.close()


def test_purge_empties_new_tables(conn: sqlite3.Connection, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ATTN_HOME", str(tmp_path))
    _session(conn)
    p = store.create_project(conn, "p")
    with conn:
        conn.execute("INSERT INTO user_messages (session_id, ts, text, chars) VALUES ('s1', 1, 'a', 1)")
        conn.execute("INSERT INTO project_events (project_id, ts, kind) VALUES (?, 1, 'commit')", (p.id,))
        conn.execute("INSERT INTO alerts (ts, level, kind, text) VALUES (1, 1, 'k', 't')")
        conn.execute("INSERT INTO mute (id, until_ts) VALUES (1, 5)")
    control.purge(conn)
    for t in ("user_messages", "project_events", "alerts", "mute"):
        assert conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0


def test_merge_project_moves_events(conn: sqlite3.Connection) -> None:
    a = store.create_project(conn, "a")
    b = store.create_project(conn, "b")
    with conn:
        conn.execute("INSERT INTO project_events (project_id, ts, kind, ext_id) VALUES (?, 1, 'commit', 'h')", (a.id,))
    store.merge_project(conn, a.id, b.id)
    assert conn.execute("SELECT project_id FROM project_events").fetchone()[0] == b.id
