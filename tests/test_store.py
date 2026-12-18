from __future__ import annotations

import sqlite3
import threading
from datetime import date, datetime, time
from pathlib import Path

import pytest

from attn import store

EXPECTED_TABLES = {
    "projects", "path_map", "sessions", "agent_turns",
    "focus_segments", "daily_intent", "collector_state",
}

V1_SCHEMA = """
CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT NOT NULL, root_path TEXT UNIQUE,
    source TEXT NOT NULL CHECK (source IN ('imported','discovered','manual')),
    first_seen_at INTEGER NOT NULL);
CREATE TABLE path_map (path TEXT PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    method TEXT NOT NULL CHECK (method IN ('git','dir','manual')));
CREATE TABLE sessions (id TEXT PRIMARY KEY, tool TEXT NOT NULL, project_id INTEGER
    REFERENCES projects(id) ON DELETE SET NULL, cwd TEXT, title TEXT,
    started_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL);
INSERT INTO projects VALUES (1, 'alpha', 'c:\\alpha', 'imported', 1000);
INSERT INTO path_map VALUES ('c:\\alpha', 1, 'git');
INSERT INTO path_map VALUES ('c:\\alpha\\sub', 1, 'manual');
INSERT INTO sessions VALUES ('s1', 'claude', 1, 'c:\\alpha', NULL, 1, 2);
PRAGMA user_version = 1;
"""


def local_ms(*args: int) -> int:
    return int(datetime(*args).timestamp() * 1000)


def table_names(conn) -> set[str]:
    rows = conn.execute("select name from sqlite_master where type='table'")
    return {r[0] for r in rows}


class TestLocation:
    def test_attn_home_env(self, monkeypatch, tmp_path: Path):
        monkeypatch.setenv("ATTN_HOME", str(tmp_path / "h"))
        monkeypatch.delenv("ATTN_DB", raising=False)
        assert store.attn_home() == tmp_path / "h"
        assert store.default_db_path() == tmp_path / "h" / "attn.db"

    def test_default_home_is_localappdata(self, monkeypatch, tmp_path: Path):
        monkeypatch.delenv("ATTN_HOME", raising=False)
        monkeypatch.delenv("ATTN_DB", raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
        assert store.attn_home() == tmp_path / "lad" / "AttentionAgent"
        assert store.default_db_path() == tmp_path / "lad" / "AttentionAgent" / "attn.db"

    def test_attn_db_overrides_file(self, monkeypatch, tmp_path: Path):
        monkeypatch.setenv("ATTN_DB", str(tmp_path / "env.db"))
        assert store.default_db_path() == tmp_path / "env.db"


class TestConnection:
    def test_creates_all_tables(self, conn):
        assert EXPECTED_TABLES <= table_names(conn)

    def test_wal_and_busy_timeout(self, conn):
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    def test_creates_parent_directory(self, tmp_path: Path):
        db = tmp_path / "nested" / "dir" / "attn.db"
        store.connect(db).close()
        assert db.exists()

    def test_reopen_current_version_runs_no_ddl(self, tmp_path: Path):
        db = tmp_path / "x.db"
        store.connect(db).close()
        c = store.connect(db)
        statements: list[str] = []
        c.set_trace_callback(statements.append)
        store.migrate(c)
        c.close()
        assert not [s for s in statements if s.lstrip().upper().startswith(("CREATE", "PRAGMA USER_VERSION ="))]

    def test_reopen_keeps_data(self, tmp_path: Path):
        db = tmp_path / "x.db"
        c1 = store.connect(db)
        p = store.get_or_create_project(c1, "c:\\a", "a", "discovered")
        c1.close()
        c2 = store.connect(db)
        assert [x.id for x in store.list_projects(c2)] == [p.id]
        c2.close()

    def test_refuses_newer_schema(self, tmp_path: Path):
        db = tmp_path / "future.db"
        raw = sqlite3.connect(db)
        raw.execute(f"PRAGMA user_version = {store.SCHEMA_VERSION + 1}")
        raw.close()
        with pytest.raises(store.SchemaTooNewError):
            store.connect(db)

    def test_read_only_opens_with_mode_ro(self, tmp_path: Path):
        db = tmp_path / "x.db"
        store.connect(db).close()
        reader = store.connect(db, read_only=True)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("insert into projects (name, source, first_seen_at) values ('x','manual',1)")
        reader.close()

    def test_read_only_on_old_schema_migrates_first(self, tmp_path: Path):
        db = tmp_path / "v1.db"
        raw = sqlite3.connect(db)
        raw.executescript(V1_SCHEMA)
        raw.close()
        reader = store.connect(db, read_only=True)
        [p] = store.list_projects(reader)
        assert p.kind == "normal"
        assert reader.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        reader.close()

    def test_migration_rechecks_version_under_lock(self, tmp_path: Path):
        """两个进程同时首次连接：后拿到锁的那个不能用过期的版本号再迁移一次。"""
        db = tmp_path / "race.db"
        late = sqlite3.connect(db)
        late.row_factory = sqlite3.Row
        assert late.execute("PRAGMA user_version").fetchone()[0] == 0  # stale read
        first = store.connect(db)
        s = store.scratch_project(first)
        first.close()
        store.migrate(late)  # must notice the schema is already current
        late.close()
        again = store.connect(db)
        assert store.get_project(again, s.id).kind == "scratch"
        again.close()

    def test_busy_lock_error_is_not_masked(self, tmp_path: Path, monkeypatch):
        db = tmp_path / "busy.db"
        raw = sqlite3.connect(db)
        raw.executescript(V1_SCHEMA)
        raw.close()
        blocker = sqlite3.connect(db, timeout=0)
        blocker.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(store, "BUSY_TIMEOUT_MS", 50)
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                store.connect(db)
        finally:
            blocker.rollback()
            blocker.close()

    def test_read_only_on_missing_db_creates_schema_first(self, tmp_path: Path):
        reader = store.connect(tmp_path / "new.db", read_only=True)
        assert store.list_projects(reader) == []
        reader.close()

    def test_connection_is_bound_to_thread(self, conn):
        errors: list[Exception] = []

        def use():
            try:
                conn.execute("select 1")
            except sqlite3.ProgrammingError as exc:
                errors.append(exc)

        t = threading.Thread(target=use)
        t.start()
        t.join()
        assert errors, "sqlite connections must not be shared across threads"


class TestMigrationV1toV2:
    def make_v1(self, tmp_path: Path) -> Path:
        db = tmp_path / "v1.db"
        raw = sqlite3.connect(db)
        raw.executescript(V1_SCHEMA)
        raw.close()
        return db

    def test_upgrades_and_keeps_rows(self, tmp_path: Path):
        c = store.connect(self.make_v1(tmp_path))
        assert c.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        [p] = store.list_projects(c)
        assert (p.id, p.name, p.kind, p.source, p.first_seen_at) == (1, "alpha", "normal", "imported", 1000)
        assert store.get_path_map(c, "c:\\alpha\\sub").method == "manual"
        assert c.execute("select project_id from sessions where id='s1'").fetchone()[0] == 1
        assert EXPECTED_TABLES <= table_names(c)
        c.close()

    def test_scratch_method_allowed_after_upgrade(self, tmp_path: Path):
        c = store.connect(self.make_v1(tmp_path))
        s = store.scratch_project(c)
        store.set_path_map(c, "c:\\docs\\codex\\x", s.id, "scratch")
        assert store.get_path_map(c, "c:\\docs\\codex\\x").method == "scratch"
        c.close()

    def test_foreign_keys_intact_after_upgrade(self, tmp_path: Path):
        c = store.connect(self.make_v1(tmp_path))
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        c.close()


class TestMigrationV2toV3:
    def test_adds_turn_ext_id(self, tmp_path: Path):
        db = tmp_path / "v1.db"
        raw = sqlite3.connect(db)
        raw.executescript(V1_SCHEMA)
        raw.close()
        c = store.connect(db)
        cols = {r[1] for r in c.execute("PRAGMA table_info(agent_turns)")}
        assert "ext_id" in cols
        c.close()

    def test_fresh_db_has_ext_id(self, conn):
        cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_turns)")}
        assert "ext_id" in cols


class TestProjects:
    def test_get_or_create_returns_same_project(self, conn):
        a = store.get_or_create_project(conn, "c:\\repo", "repo", "imported")
        b = store.get_or_create_project(conn, "c:\\repo", "repo", "discovered")
        assert a == b
        assert b.source == "imported"  # existing source is kept

    def test_first_seen_is_utc_ms(self, conn):
        before = store.now_ms()
        p = store.get_or_create_project(conn, "c:\\r", "r", "discovered")
        assert before <= p.first_seen_at <= store.now_ms()
        assert p.kind == "normal"

    def test_rejects_unknown_source(self, conn):
        with pytest.raises(ValueError):
            store.get_or_create_project(conn, "c:\\r", "r", "bogus")

    def test_manual_project_without_root(self, conn):
        p = store.create_project(conn, "Side stuff")
        assert p.source == "manual" and p.root_path is None
        assert store.get_project(conn, p.id) == p

    def test_get_missing_project_returns_none(self, conn):
        assert store.get_project(conn, 999) is None

    def test_scratch_project_is_singleton(self, conn):
        a = store.scratch_project(conn)
        b = store.scratch_project(conn)
        assert a == b
        assert a.kind == "scratch" and a.name == store.SCRATCH_NAME and a.root_path is None
        assert [p.id for p in store.list_projects(conn) if p.kind == "scratch"] == [a.id]

    def test_path_map_roundtrip_and_replace(self, conn):
        p = store.get_or_create_project(conn, "c:\\r", "r", "discovered")
        q = store.create_project(conn, "other")
        store.set_path_map(conn, "c:\\r\\sub", p.id, "git")
        assert store.get_path_map(conn, "c:\\r\\sub") == store.PathMapping("c:\\r\\sub", p.id, "git")
        store.set_path_map(conn, "c:\\r\\sub", q.id, "manual")
        assert store.get_path_map(conn, "c:\\r\\sub").method == "manual"
        assert store.manual_mappings(conn) == [store.PathMapping("c:\\r\\sub", q.id, "manual")]

    def test_discovered_mapping_never_replaces_manual(self, conn):
        p = store.create_project(conn, "manual target")
        q = store.get_or_create_project(conn, "c:\\r", "r", "discovered")
        store.set_path_map(conn, "c:\\r", p.id, "manual")
        store.set_path_map(conn, "c:\\r", q.id, "git")
        assert store.get_path_map(conn, "c:\\r") == store.PathMapping("c:\\r", p.id, "manual")

    def test_rejects_unknown_method(self, conn):
        p = store.create_project(conn, "x")
        with pytest.raises(ValueError):
            store.set_path_map(conn, "c:\\x", p.id, "guess")

    def test_method_counts(self, conn):
        p = store.get_or_create_project(conn, "c:\\r", "r", "discovered")
        store.set_path_map(conn, "c:\\r", p.id, "git")
        store.set_path_map(conn, "c:\\r\\a", p.id, "git")
        store.set_path_map(conn, "c:\\other", p.id, "manual")
        assert store.project_method_counts(conn) == {p.id: {"git": 2, "manual": 1}}


class TestDay:
    def test_two_am_belongs_to_previous_day(self):
        assert store.day_of(local_ms(2026, 12, 14, 2, 0)) == date(2026, 12, 13)

    def test_just_before_boundary_is_previous_day(self):
        assert store.day_of(local_ms(2026, 12, 14, 4, 59, 59)) == date(2026, 12, 13)

    def test_boundary_belongs_to_current_day(self):
        assert store.day_of(local_ms(2026, 12, 14, 5, 0)) == date(2026, 12, 14)

    def test_after_boundary_is_current_day(self):
        assert store.day_of(local_ms(2026, 12, 14, 23, 59)) == date(2026, 12, 14)

    def test_boundary_is_configurable(self):
        ts = local_ms(2026, 12, 14, 5, 30)
        assert store.day_of(ts, boundary=time(6, 0)) == date(2026, 12, 13)
        assert store.day_of(ts, boundary=time(0, 0)) == date(2026, 12, 14)

    def test_day_bounds_cover_boundary_to_boundary(self):
        start, end = store.day_bounds(date(2026, 12, 13))
        assert start == local_ms(2026, 12, 13, 5, 0)
        assert end == local_ms(2026, 12, 14, 5, 0)
        assert store.day_of(start) == date(2026, 12, 13)
        assert store.day_of(end - 1) == date(2026, 12, 13)
        assert store.day_of(end) == date(2026, 12, 14)
