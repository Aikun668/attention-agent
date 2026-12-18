"""SQLite storage: schema (技术方案第 5 节), migrations, project / path_map access, day math.

Connection model
  - WAL journal + busy_timeout, so the daemon, the hook-inbox reader and the CLI
    can share one file. A connection belongs to the thread that opened it.
  - Migrations run only when PRAGMA user_version < SCHEMA_VERSION. A database
    written by a newer version is refused instead of being downgraded.
  - read_only=True opens with mode=ro and never takes the write lock.

All timestamps are UTC epoch milliseconds (INTEGER). A "day" is a local calendar
day that starts at a configurable boundary (default 05:00 local time).
"""
from __future__ import annotations

import sqlite3
import time as _time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import quote

from attn import paths

SCHEMA_VERSION = 5
BUSY_TIMEOUT_MS = 5000
DAY_BOUNDARY = time(5, 0)
PROJECT_SOURCES = frozenset({"imported", "discovered", "manual"})
PROJECT_KINDS = frozenset({"normal", "scratch"})
MAP_METHODS = frozenset({"git", "dir", "manual", "scratch"})
SCRATCH_NAME = "Codex 临时对话"

_PROJECTS_V2 = """
CREATE TABLE projects (
    id            INTEGER PRIMARY KEY,
    name          TEXT    NOT NULL,
    root_path     TEXT    UNIQUE,
    kind          TEXT    NOT NULL DEFAULT 'normal' CHECK (kind IN ('normal','scratch')),
    source        TEXT    NOT NULL CHECK (source IN ('imported','discovered','manual')),
    first_seen_at INTEGER NOT NULL
)"""
_PATH_MAP_V2 = """
CREATE TABLE path_map (
    path       TEXT    PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    method     TEXT    NOT NULL CHECK (method IN ('git','dir','manual','scratch'))
)"""
_OTHER_TABLES = """
CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT    PRIMARY KEY,
    tool         TEXT    NOT NULL CHECK (tool IN ('claude','codex')),
    project_id   INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    cwd          TEXT,
    title        TEXT,
    started_at   INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_turns (
    id         INTEGER PRIMARY KEY,
    session_id TEXT    NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    started_at INTEGER NOT NULL,
    ended_at   INTEGER,
    end_reason TEXT CHECK (end_reason IN ('complete','interrupted','next_prompt','timeout'))
);
CREATE TABLE IF NOT EXISTS focus_segments (
    id          INTEGER PRIMARY KEY,
    started_at  INTEGER NOT NULL,
    ended_at    INTEGER NOT NULL,
    kind        TEXT    NOT NULL CHECK (kind IN ('engaged','idle','outside')),
    app         TEXT,
    session_id  TEXT    REFERENCES sessions(id) ON DELETE SET NULL,
    project_id  INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    match_level TEXT CHECK (match_level IN ('session','project','app'))
);
CREATE TABLE IF NOT EXISTS daily_intent (
    day             TEXT    PRIMARY KEY,
    main_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    side_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    declared_at     INTEGER NOT NULL,
    skipped         INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS collector_state (
    source TEXT    NOT NULL,
    file   TEXT    NOT NULL,
    offset INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, file)
);
"""
_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_path_map_project ON path_map(project_id);
CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_id);
CREATE INDEX IF NOT EXISTS idx_turns_session    ON agent_turns(session_id, started_at);
CREATE INDEX IF NOT EXISTS idx_segments_time    ON focus_segments(started_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_scratch ON projects(kind) WHERE kind = 'scratch';
"""


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer version of attn."""


@dataclass(frozen=True)
class Project:
    id: int
    name: str
    root_path: str | None
    kind: str
    source: str
    first_seen_at: int


@dataclass(frozen=True)
class PathMapping:
    path: str
    project_id: int
    method: str


# ---------------------------------------------------------------- location

attn_home = paths.attn_home
default_db_path = paths.db_path


# ---------------------------------------------------------------- connection

def _configure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def connect(path: Path | str | None = None, read_only: bool = False) -> sqlite3.Connection:
    """Open the database.

    Writers switch to WAL and migrate if needed. Readers open with mode=ro and never
    write, except that a missing or out-of-date database is first created/migrated
    through a short-lived writer connection (otherwise the reader would see an old
    schema).
    """
    db_path = Path(path) if path is not None else default_db_path()
    if read_only:
        if not db_path.exists():
            _open_writer(db_path).close()
        conn = _open_reader(db_path)
        if _check_version(conn) < SCHEMA_VERSION:
            conn.close()
            _open_writer(db_path).close()
            conn = _open_reader(db_path)
            _check_version(conn)
        return conn
    return _open_writer(db_path)


def _open_reader(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(db_path.as_posix(), safe='/:')}?mode=ro"
    return _configure(sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000))


def _open_writer(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _configure(sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_MS / 1000))
    try:
        if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            conn.execute("PRAGMA journal_mode = WAL")
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _check_version(conn: sqlite3.Connection) -> int:
    version = _user_version(conn)
    if version > SCHEMA_VERSION:
        conn.close()
        raise SchemaTooNewError(
            f"database schema v{version} is newer than this attn (v{SCHEMA_VERSION})")
    return version


def migrate(conn: sqlite3.Connection) -> None:
    """Bring the schema to SCHEMA_VERSION. No-op (no DDL, no writes) when current.

    The version is read again after taking the write lock, so two processes that
    connect at the same time cannot both run the same migration step.
    """
    if _check_version(conn) == SCHEMA_VERSION:
        return
    # from-version -> (step, to-version)
    steps: dict[int, tuple[Callable[[sqlite3.Connection], None], int]] = {
        0: (_create_v2, 2),
        1: (_upgrade_v1_to_v2, 2),
        2: (_upgrade_v2_to_v3, 3),
        3: (_upgrade_v3_to_v4, 4),
        4: (_upgrade_v4_to_v5, 5),
    }
    conn.execute("PRAGMA foreign_keys = OFF")  # table rebuilds; re-enabled below
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = _user_version(conn)  # authoritative: we hold the write lock now
        if version > SCHEMA_VERSION:
            raise SchemaTooNewError(
                f"database schema v{version} is newer than this attn (v{SCHEMA_VERSION})")
        while version < SCHEMA_VERSION:
            step, version = steps[version]
            step(conn)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"foreign key violations after migration: {len(violations)}")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


_V4_TABLES = """
CREATE TABLE IF NOT EXISTS user_messages (
    id         INTEGER PRIMARY KEY,
    session_id TEXT    NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    ts         INTEGER NOT NULL,
    text       TEXT,
    chars      INTEGER NOT NULL,
    ext_id     TEXT,
    UNIQUE (session_id, ts)
);
CREATE TABLE IF NOT EXISTS project_events (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    ts         INTEGER NOT NULL,
    kind       TEXT    NOT NULL CHECK (kind IN ('commit','dirty')),
    summary    TEXT,
    ext_id     TEXT,
    UNIQUE (project_id, kind, ext_id)
);
CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY,
    ts          INTEGER NOT NULL,
    level       INTEGER NOT NULL CHECK (level IN (1,2,3)),
    kind        TEXT    NOT NULL,
    text        TEXT    NOT NULL,
    session_ids TEXT    NOT NULL DEFAULT '[]',
    user_action TEXT    NOT NULL DEFAULT 'none'
                CHECK (user_action IN ('go_back','ack','pass','none'))
);
CREATE TABLE IF NOT EXISTS mute (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    until_ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_time    ON user_messages(ts);
CREATE INDEX IF NOT EXISTS idx_messages_session ON user_messages(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_pevents_time     ON project_events(ts);
CREATE INDEX IF NOT EXISTS idx_alerts_time      ON alerts(ts);
"""


def _upgrade_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Line states (执行中 / 输出完成 / 待处理): when an open turn started waiting for the
    user (permission prompt) and when it last went on again (a tool result after it)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_turns)")}
    if "wait_at" not in cols:
        conn.execute("ALTER TABLE agent_turns ADD COLUMN wait_at INTEGER")
    if "resumed_at" not in cols:
        conn.execute("ALTER TABLE agent_turns ADD COLUMN resumed_at INTEGER")


def _upgrade_v3_to_v4(conn: sqlite3.Connection) -> None:
    """M1: user message text and length, agent output length (no text), project
    events from git, alerts and the mute window."""
    if "output_chars" not in {r[1] for r in conn.execute("PRAGMA table_info(agent_turns)")}:
        conn.execute("ALTER TABLE agent_turns ADD COLUMN output_chars INTEGER")
    _run_script(conn, _V4_TABLES)


def _upgrade_v2_to_v3(conn: sqlite3.Connection) -> None:
    """agent_turns.ext_id: the tool's own id for a turn (Claude prompt_id, Codex turn_id),
    used to match prompt and end events from different sources.
    collector_state.head: hash of a file's first bytes, to notice a replaced file."""
    conn.execute("ALTER TABLE agent_turns ADD COLUMN ext_id TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_ext ON agent_turns(session_id, ext_id)")
    conn.execute("ALTER TABLE collector_state ADD COLUMN head TEXT")


def _create_v2(conn: sqlite3.Connection) -> None:
    conn.execute(_PROJECTS_V2)
    conn.execute(_PATH_MAP_V2)
    _run_script(conn, _OTHER_TABLES + _INDEXES)


def _upgrade_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Add projects.kind and method='scratch' by rebuilding both tables.

    Uses create-new / copy / drop-old / rename-new. Renaming the *old* table instead
    would make SQLite rewrite the foreign keys of sessions etc. to the old name.
    """
    conn.execute(_PROJECTS_V2.replace("CREATE TABLE projects", "CREATE TABLE projects_v2"))
    conn.execute("INSERT INTO projects_v2 (id, name, root_path, kind, source, first_seen_at) "
                 "SELECT id, name, root_path, 'normal', source, first_seen_at FROM projects")
    conn.execute(_PATH_MAP_V2.replace("CREATE TABLE path_map", "CREATE TABLE path_map_v2")
                 .replace("REFERENCES projects(id)", "REFERENCES projects_v2(id)"))
    conn.execute("INSERT INTO path_map_v2 SELECT path, project_id, method FROM path_map")
    conn.execute("DROP TABLE path_map")
    conn.execute("DROP TABLE projects")
    conn.execute("ALTER TABLE projects_v2 RENAME TO projects")
    conn.execute("ALTER TABLE path_map_v2 RENAME TO path_map")
    _run_script(conn, _OTHER_TABLES + _INDEXES)


def _run_script(conn: sqlite3.Connection, script: str) -> None:
    # executescript() would COMMIT the open transaction, so run statements one by one
    for statement in script.split(";"):
        if statement.strip():
            conn.execute(statement)


# ---------------------------------------------------------------- time

def now_ms() -> int:
    return int(_time.time() * 1000)


def day_of(ts_ms: int, boundary: time = DAY_BOUNDARY) -> date:
    """Local "day" a UTC timestamp belongs to; times before `boundary` count as the previous day."""
    local = datetime.fromtimestamp(ts_ms / 1000)
    shift = timedelta(hours=boundary.hour, minutes=boundary.minute, seconds=boundary.second)
    return (local - shift).date()


def day_bounds(day: date, boundary: time = DAY_BOUNDARY) -> tuple[int, int]:
    """[start, end) of a day in UTC epoch ms."""
    start = datetime.combine(day, boundary)
    end = datetime.combine(day + timedelta(days=1), boundary)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


# ---------------------------------------------------------------- projects

def _project(row: sqlite3.Row | None) -> Project | None:
    if row is None:
        return None
    return Project(row["id"], row["name"], row["root_path"], row["kind"], row["source"],
                   row["first_seen_at"])


def get_project(conn: sqlite3.Connection, project_id: int) -> Project | None:
    return _project(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())


def list_projects(conn: sqlite3.Connection) -> list[Project]:
    return [_project(r) for r in conn.execute("SELECT * FROM projects ORDER BY id")]


def _check_source(source: str) -> None:
    if source not in PROJECT_SOURCES:
        raise ValueError(f"unknown project source: {source!r}")


def get_or_create_project(conn: sqlite3.Connection, root_path: str, name: str,
                          source: str) -> Project:
    """Project for a normalized root path. An existing project keeps its original source."""
    _check_source(source)
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO projects (name, root_path, source, first_seen_at) "
            "VALUES (?, ?, ?, ?)", (name, root_path, source, now_ms()))
    row = conn.execute("SELECT * FROM projects WHERE root_path = ?", (root_path,)).fetchone()
    return _project(row)


def create_project(conn: sqlite3.Connection, name: str, source: str = "manual",
                   root_path: str | None = None) -> Project:
    _check_source(source)
    with conn:
        cur = conn.execute(
            "INSERT INTO projects (name, root_path, source, first_seen_at) VALUES (?, ?, ?, ?)",
            (name, root_path, source, now_ms()))
    return get_project(conn, cur.lastrowid)


def scratch_project(conn: sqlite3.Connection, source: str = "discovered") -> Project:
    """The single "Codex 临时对话" project (技术方案 6.7), created on first use."""
    _check_source(source)
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO projects (name, root_path, kind, source, first_seen_at) "
            "VALUES (?, NULL, 'scratch', ?, ?)", (SCRATCH_NAME, source, now_ms()))
    return _project(conn.execute("SELECT * FROM projects WHERE kind = 'scratch'").fetchone())


# ---------------------------------------------------------------- path_map

def get_path_map(conn: sqlite3.Connection, path: str) -> PathMapping | None:
    row = conn.execute("SELECT * FROM path_map WHERE path = ?", (path,)).fetchone()
    return PathMapping(row["path"], row["project_id"], row["method"]) if row else None


def set_path_map(conn: sqlite3.Connection, path: str, project_id: int, method: str) -> None:
    if method not in MAP_METHODS:
        raise ValueError(f"unknown path_map method: {method!r}")
    # A manual row is only ever replaced by another manual assignment.
    guard = "" if method == "manual" else " WHERE path_map.method <> 'manual'"
    with conn:
        conn.execute(
            "INSERT INTO path_map (path, project_id, method) VALUES (?, ?, ?) "
            "ON CONFLICT(path) DO UPDATE SET project_id = excluded.project_id, "
            "method = excluded.method" + guard, (path, project_id, method))


def find_project_by_root(conn: sqlite3.Connection, root_path: str) -> Project | None:
    return _project(conn.execute("SELECT * FROM projects WHERE root_path = ?",
                                 (root_path,)).fetchone())


def mapping_count(conn: sqlite3.Connection, project_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM path_map WHERE project_id = ?",
                        (project_id,)).fetchone()[0]


def reroot_project(conn: sqlite3.Connection, project_id: int, root_path: str, name: str) -> Project:
    with conn:
        conn.execute("UPDATE projects SET root_path = ?, name = ? WHERE id = ?",
                     (root_path, name, project_id))
    return get_project(conn, project_id)


def merge_project(conn: sqlite3.Connection, src_id: int, dst_id: int) -> None:
    """Move everything that points at `src_id` to `dst_id`, then delete `src_id`.

    Used when a fallback project created during import turns out to belong to a
    git repository once git can answer. `dst` becomes imported if `src` was.
    """
    if src_id == dst_id:
        return
    with conn:
        conn.execute("UPDATE projects SET source = 'imported' WHERE id = ? AND EXISTS "
                     "(SELECT 1 FROM projects WHERE id = ? AND source = 'imported')",
                     (dst_id, src_id))
        for table, column in (("path_map", "project_id"), ("sessions", "project_id"),
                              ("focus_segments", "project_id"),
                              ("daily_intent", "main_project_id"),
                              ("daily_intent", "side_project_id")):
            conn.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (dst_id, src_id))
        # the same commit may already be recorded under dst; the leftover goes with src
        conn.execute("UPDATE OR IGNORE project_events SET project_id = ? WHERE project_id = ?",
                     (dst_id, src_id))
        conn.execute("DELETE FROM projects WHERE id = ?", (src_id,))


def manual_mappings(conn: sqlite3.Connection) -> list[PathMapping]:
    rows = conn.execute("SELECT * FROM path_map WHERE method = 'manual' ORDER BY path")
    return [PathMapping(r["path"], r["project_id"], r["method"]) for r in rows]


def project_method_counts(conn: sqlite3.Connection) -> dict[int, dict[str, int]]:
    """{project_id: {method: number of mapped paths}}."""
    out: dict[int, dict[str, int]] = {}
    rows = conn.execute(
        "SELECT project_id, method, COUNT(*) AS n FROM path_map GROUP BY project_id, method")
    for r in rows:
        out.setdefault(r["project_id"], {})[r["method"]] = r["n"]
    return out
