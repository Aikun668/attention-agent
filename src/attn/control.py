"""pause / resume / purge (技术方案 7, 验收 D3).

pause writes a flag file that attn-hook and attnd check; purge empties every
table and deletes the hook inbox. The schema itself is kept so attnd can keep
running against the same database.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from attn import paths

# children before parents, so foreign keys never block a delete
PURGE_ORDER = ("user_messages", "agent_turns", "focus_segments", "daily_intent",
               "collector_state", "project_events", "alerts", "mute", "path_map", "sessions",
               "projects")


@dataclass(frozen=True)
class PurgeResult:
    rows: int
    inbox_removed: bool


def pause() -> bool:
    """True if monitoring was running and is now paused."""
    flag = paths.paused_flag()
    if flag.exists():
        return False
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.touch()
    return True


def resume() -> bool:
    """True if monitoring was paused and is now running."""
    flag = paths.paused_flag()
    if not flag.exists():
        return False
    flag.unlink()
    return True


def purge(conn: sqlite3.Connection) -> PurgeResult:
    rows = 0
    with conn:
        for table in PURGE_ORDER:
            rows += conn.execute(f"DELETE FROM {table}").rowcount
    inbox = paths.claude_inbox()
    removed = inbox.exists()
    inbox.unlink(missing_ok=True)
    return PurgeResult(rows, removed)


# ---------------------------------------------------------------- stop request (attn teardown)

def request_stop() -> None:
    flag = paths.stop_request_flag()
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.touch()


def stop_requested() -> bool:
    return paths.stop_request_flag().exists()


def take_stop_request() -> bool:
    """True (and the flag is removed) if a stop was requested."""
    flag = paths.stop_request_flag()
    if not flag.exists():
        return False
    flag.unlink(missing_ok=True)
    return True


def clear_stop_request() -> None:
    paths.stop_request_flag().unlink(missing_ok=True)
