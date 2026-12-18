"""Load what the rules need from the fact store (read-only, a bounded time window)."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from attn import ingest, store
from attn.rules.config import RulesConfig
from attn.rules.signals import Msg, Seg, Turn

LOOKBACK_EXTRA_MS = 60 * 60_000  # answers that ended up to an hour before the window still matter


@dataclass(frozen=True)
class SessionInfo:
    id: str
    tool: str
    title: str | None
    project_id: int | None


@dataclass(frozen=True)
class Facts:
    now: int
    msgs: list[Msg]
    turns: list[Turn]
    segs: list[Seg]
    sessions: dict[str, SessionInfo]
    projects: dict[int, str]
    main_project_id: int | None
    muted_until: int | None


def window_start(now: int, cfg: RulesConfig) -> int:
    return now - max(cfg.active_window_s, cfg.rr_window_s) * 1000 - LOOKBACK_EXTRA_MS


def load(conn: sqlite3.Connection, now: int, cfg: RulesConfig) -> Facts:
    start = window_start(now, cfg)
    msgs = [Msg(r["id"], r["session_id"], r["ts"], r["chars"], r["text"]) for r in conn.execute(
        "SELECT id, session_id, ts, chars, text FROM user_messages WHERE ts >= ? AND ts <= ? ORDER BY ts",
        (start, now))]
    turns = [Turn(r["session_id"], r["started_at"], r["ended_at"], r["end_reason"], r["output_chars"],
                  r["wait_at"], r["resumed_at"])
             for r in conn.execute(
                 "SELECT session_id, started_at, ended_at, end_reason, output_chars, wait_at, resumed_at "
                 "FROM agent_turns "
                 "WHERE started_at <= ? AND (ended_at IS NULL OR ended_at >= ?) "
                 "AND started_at >= ? ORDER BY started_at",
                 (now, start, start - ingest.MAX_TURN_MS))]
    segs = [Seg(r["started_at"], r["ended_at"], r["session_id"]) for r in conn.execute(
        "SELECT started_at, ended_at, session_id FROM focus_segments "
        "WHERE kind = 'engaged' AND ended_at >= ? AND started_at <= ?", (start, now))]
    ids = {m.session_id for m in msgs} | {t.session_id for t in turns}
    sessions = _sessions(conn, ids)
    pids = {s.project_id for s in sessions.values() if s.project_id is not None}
    main = main_project(conn, now)
    if main is not None:
        pids.add(main)
    return Facts(now, msgs, turns, segs, sessions, _project_names(conn, pids), main, muted_until(conn, now))


def _sessions(conn: sqlite3.Connection, ids: set[str]) -> dict[str, SessionInfo]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT id, tool, title, project_id FROM sessions WHERE id IN ({marks})",
                        tuple(ids))
    return {r["id"]: SessionInfo(r["id"], r["tool"], r["title"], r["project_id"]) for r in rows}


def _project_names(conn: sqlite3.Connection, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {r["id"]: r["name"] for r in conn.execute(
        f"SELECT id, name FROM projects WHERE id IN ({marks})", tuple(ids))}


def main_project(conn: sqlite3.Connection, now: int) -> int | None:
    row = conn.execute("SELECT main_project_id FROM daily_intent WHERE day = ?",
                       (store.day_of(now).isoformat(),)).fetchone()
    return row["main_project_id"] if row else None


# ---------------------------------------------------------------- mute (1 小时别管我)

def muted_until(conn: sqlite3.Connection, now: int) -> int | None:
    row = conn.execute("SELECT until_ts FROM mute WHERE id = 1").fetchone()
    return row["until_ts"] if row and row["until_ts"] > now else None


def set_mute(conn: sqlite3.Connection, until_ts: int | None) -> None:
    """Mute alerts (level 2+) until `until_ts`; None ends the mute."""
    with conn:
        if until_ts is None:
            conn.execute("DELETE FROM mute")
        else:
            conn.execute("INSERT INTO mute (id, until_ts) VALUES (1, ?) "
                         "ON CONFLICT(id) DO UPDATE SET until_ts = excluded.until_ts", (until_ts,))
