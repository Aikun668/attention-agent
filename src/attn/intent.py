"""Start-of-day main-line declaration (技术方案 6.6).

The popup appears on the first `engaged` segment after 05:00 when the day has no
`daily_intent` row yet. It shows yesterday's review and the projects touched in
the last 7 days (scratch excluded). Main line is required, side line optional,
and the user can skip; the tray can re-declare at any time.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from attn import report, store
from attn.metrics import Intent

RECENT_DAYS = 7
DAY_MS = 24 * 3600_000


@dataclass(frozen=True)
class PopupModel:
    day: date
    yesterday_report: str
    choices: list[store.Project]


def needs_prompt(conn: sqlite3.Connection, day: date) -> bool:
    start, end = store.day_bounds(day)
    if conn.execute("SELECT 1 FROM daily_intent WHERE day = ?", (day.isoformat(),)).fetchone():
        return False
    row = conn.execute("SELECT 1 FROM focus_segments WHERE kind = 'engaged' "
                       "AND started_at >= ? AND started_at < ? LIMIT 1", (start, end)).fetchone()
    return row is not None


def get(conn: sqlite3.Connection, day: date) -> Intent | None:
    row = conn.execute("SELECT main_project_id, side_project_id, skipped FROM daily_intent "
                       "WHERE day = ?", (day.isoformat(),)).fetchone()
    return Intent(row[0], row[1], bool(row[2])) if row else None


def _exists(conn: sqlite3.Connection, project_id: int) -> bool:
    return conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone() is not None


def declare(conn: sqlite3.Connection, day: date, main_id: int | None, side_id: int | None,
            now: int | None = None) -> None:
    """Record (or replace) the day's main line and optional side line."""
    if main_id is None:
        raise ValueError("主线必选")
    if side_id is not None and side_id == main_id:
        raise ValueError("副线不能和主线相同")
    for pid in (main_id, side_id):
        if pid is not None and not _exists(conn, pid):
            raise ValueError(f"项目不存在：{pid}")
    ts = store.now_ms() if now is None else now
    with conn:
        conn.execute(
            "INSERT INTO daily_intent (day, main_project_id, side_project_id, declared_at, skipped) "
            "VALUES (?, ?, ?, ?, 0) ON CONFLICT(day) DO UPDATE SET "
            "main_project_id = excluded.main_project_id, side_project_id = excluded.side_project_id, "
            "declared_at = excluded.declared_at, skipped = 0",
            (day.isoformat(), main_id, side_id, ts))


def skip(conn: sqlite3.Connection, day: date, now: int | None = None) -> None:
    """Mark the day as skipped, unless a declaration already exists."""
    ts = store.now_ms() if now is None else now
    with conn:
        conn.execute("INSERT OR IGNORE INTO daily_intent (day, main_project_id, side_project_id, "
                     "declared_at, skipped) VALUES (?, NULL, NULL, ?, 1)", (day.isoformat(), ts))


def recent_projects(conn: sqlite3.Connection, now: int | None = None,
                    days: int = RECENT_DAYS) -> list[store.Project]:
    """Projects with engagement or session activity in the last `days`, most recent first."""
    since = (store.now_ms() if now is None else now) - days * DAY_MS
    rows = conn.execute(
        "SELECT project_id, MAX(ts) AS last FROM ("
        "  SELECT project_id, ended_at AS ts FROM focus_segments "
        "   WHERE kind = 'engaged' AND project_id IS NOT NULL AND ended_at >= ? "
        "  UNION ALL "
        "  SELECT project_id, last_seen_at AS ts FROM sessions "
        "   WHERE project_id IS NOT NULL AND last_seen_at >= ?"
        ") GROUP BY project_id ORDER BY last DESC, project_id", (since, since)).fetchall()
    out = []
    for r in rows:
        p = store.get_project(conn, r[0])
        if p is not None and p.kind != "scratch":
            out.append(p)
    return out


def popup_model(conn: sqlite3.Connection, day: date, now: int | None = None) -> PopupModel:
    return PopupModel(day, report.day_report(conn, day - timedelta(days=1)),
                      recent_projects(conn, now))
