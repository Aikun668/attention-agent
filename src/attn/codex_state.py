"""Read Codex Desktop's state database without touching ~/.codex.

Opening state_N.sqlite in place, even with mode=ro, makes SQLite create or keep
-wal / -shm files next to it. Instead the database file and its -wal are copied
into a private temp directory and the copy is opened. The copy includes rows that
are still only in the WAL. Callers must SELECT metadata columns only (never
first_user_message / preview, which are conversation text).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

_STATE_DB = re.compile(r"^state_(\d+)\.sqlite$")
_COPY_ATTEMPTS = 3
_LOCAL_ROUTE = re.compile(r"/local/([a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})/?", re.I)


@dataclass(frozen=True)
class DesktopRoute:
    source: str
    session_id: str | None = None


def desktop_route(codex_dir: Path) -> DesktopRoute:
    """Read only the current desktop route. Never reuse a missing or ambiguous value.

    Unlike the large, WAL-backed thread catalogue, this settings database on
    Windows uses a rollback journal. Don't create WAL sidecars if that changes.
    """
    path = codex_dir / ".codex-global-state.sqlite"
    try:
        with path.open("rb") as f:
            if f.read(20)[18:] != b"\x01\x01":
                return DesktopRoute("route_unavailable")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.025)) as db:
            rows = db.execute("SELECT value FROM settings WHERE key = 'desktop-last-route-v1' "
                              "LIMIT 2").fetchall()
        if len(rows) > 1:
            return DesktopRoute("route_ambiguous")
        raw = rows[0][0] if rows else None
        if not isinstance(raw, str) or len(raw) > 512:
            return DesktopRoute("no_local_thread")
        route = json.loads(raw)
        # Sidebar selections wrap the same path in {route, row}. The row
        # identifies the sidebar location, not the selected conversation.
        if isinstance(route, dict):
            route = route.get("route")
    except (sqlite3.Error, OSError, ValueError):
        return DesktopRoute("route_unavailable")
    match = _LOCAL_ROUTE.fullmatch(route) if isinstance(route, str) else None
    if not match:
        return DesktopRoute("no_local_thread")
    return DesktopRoute("codex_route", match[1].lower())


def latest_state_db(codex_dir: Path) -> Path | None:
    """Highest-numbered state_N.sqlite in codex_dir (Codex bumps N on schema changes)."""
    if not codex_dir.is_dir():
        return None
    candidates = [(int(m.group(1)), p) for p in codex_dir.iterdir()
                  if p.is_file() and (m := _STATE_DB.match(p.name))]
    return max(candidates)[1] if candidates else None


def _fingerprint(path: Path) -> tuple:
    """(size, mtime_ns) of the db and its -wal, plus the WAL header salts.

    Taken before and after copying: any difference means Codex wrote or
    checkpointed during the copy and the copy may be torn.
    """
    parts: list[object] = []
    for p in (path, path.with_name(path.name + "-wal")):
        try:
            st = p.stat()
        except FileNotFoundError:
            parts.append(None)
            continue
        salt = b""
        if p.name.endswith("-wal") and st.st_size >= 32:
            with open(p, "rb") as fh:
                salt = fh.read(32)[16:24]
        parts.append((st.st_size, st.st_mtime_ns, salt))
    return tuple(parts)


def _copy_with_wal(src: Path, dest_dir: Path) -> Path:
    dest = dest_dir / src.name
    shutil.copyfile(src, dest)
    wal = src.with_name(src.name + "-wal")
    if wal.is_file():
        shutil.copyfile(wal, dest.with_name(dest.name + "-wal"))
    return dest


def _copy_is_sane(conn: sqlite3.Connection) -> bool:
    return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def _try_snapshot(src: Path, tmp: Path, attempt: int) -> sqlite3.Connection | None:
    work = tmp / f"try{attempt}"  # fresh dir: never pair a new db with an old -wal
    work.mkdir()
    before = _fingerprint(src)
    copy = _copy_with_wal(src, work)
    if _fingerprint(src) != before:
        log.info("codex state changed during copy, retrying")
        return None
    conn = sqlite3.connect(copy)
    try:
        if _copy_is_sane(conn):
            return conn
    except sqlite3.Error:
        pass
    conn.close()
    log.warning("codex state copy failed integrity check")
    return None


@contextmanager
def snapshot(codex_dir: Path) -> Iterator[sqlite3.Connection | None]:
    """Yield a connection to a private, consistent copy of the latest state db,
    or None if there is none or no consistent copy could be made. The copy is
    deleted on exit."""
    src = latest_state_db(codex_dir)
    if src is None:
        yield None
        return
    tmp = Path(tempfile.mkdtemp(prefix="attn-codex-"))
    conn: sqlite3.Connection | None = None
    try:
        for attempt in range(_COPY_ATTEMPTS):
            try:
                conn = _try_snapshot(src, tmp, attempt)
            except (OSError, sqlite3.Error) as exc:
                log.warning("cannot snapshot %s (attempt %d): %s", src.name, attempt + 1,
                            type(exc).__name__)
                conn = None
            if conn is not None:
                break
        yield conn
    finally:
        if conn is not None:
            conn.close()
        shutil.rmtree(tmp, ignore_errors=True)


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}


def local_thread(codex_dir: Path, sid: str) -> tuple[str | None, str | None] | None:
    """Metadata for a selected chat with no locally collected turns."""
    with snapshot(codex_dir) as db:
        if db is None:
            return None
        try:
            cols = table_columns(db, "threads")
            name = "name" if "name" in cols else "NULL"
            user = " AND (thread_source IS NULL OR thread_source='user')" if "thread_source" in cols else ""
            row = db.execute(f"SELECT cwd, {name} FROM threads WHERE id=?{user}", (sid,)).fetchone()
            if row:
                cwd, label = row
                return (cwd if isinstance(cwd, str) else None, label if isinstance(label, str) else None)
        except sqlite3.Error:
            pass
        return None
