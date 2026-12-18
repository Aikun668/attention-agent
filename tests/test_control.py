from __future__ import annotations

from attn import control, paths, store


def _fill(conn) -> None:
    p = store.get_or_create_project(conn, "c:\\a", "Alpha", "imported")
    with conn:
        conn.execute("insert into sessions values ('s1','claude',?,NULL,NULL,0,0)", (p.id,))
        conn.execute("insert into agent_turns (session_id, started_at, ended_at, end_reason) "
                     "values ('s1', 1, 2, 'complete')")
        conn.execute("insert into focus_segments (started_at, ended_at, kind, app, session_id, project_id, match_level) "
                     "values (1, 2, 'engaged', 'x', 's1', ?, 'session')", (p.id,))
        conn.execute("insert into daily_intent values ('2026-12-14', ?, NULL, 1, 0)", (p.id,))
        conn.execute("insert into collector_state (source, file, offset) values ('x', 'f', 3)")
    store.set_path_map(conn, "c:\\a", p.id, "git")


def _counts(conn) -> dict[str, int]:
    return {t: conn.execute(f"select count(*) from {t}").fetchone()[0] for t in control.PURGE_ORDER}


def test_pause_and_resume():
    assert not paths.is_paused()
    assert control.pause() is True
    assert paths.is_paused()
    assert control.pause() is False  # already paused
    assert control.resume() is True
    assert not paths.is_paused()
    assert control.resume() is False


def test_purge_clears_every_table_and_inbox(conn):
    _fill(conn)
    inbox = paths.claude_inbox()
    inbox.parent.mkdir(parents=True, exist_ok=True)
    inbox.write_text('{"hook_event_name": "Stop"}\n', encoding="utf-8")
    res = control.purge(conn)
    assert all(v == 0 for v in _counts(conn).values())
    assert res.rows > 0 and res.inbox_removed
    assert not inbox.exists()


def test_purge_covers_all_tables(conn):
    names = {r[0] for r in conn.execute("select name from sqlite_master where type='table' "
                                        "and name not like 'sqlite_%'")}
    assert names == set(control.PURGE_ORDER)


def test_purge_keeps_schema_usable(conn):
    _fill(conn)
    control.purge(conn)
    p = store.get_or_create_project(conn, "c:\\b", "Beta", "discovered")
    assert store.get_project(conn, p.id).name == "Beta"


def test_purge_without_inbox(conn):
    res = control.purge(conn)
    assert res.rows == 0 and not res.inbox_removed
