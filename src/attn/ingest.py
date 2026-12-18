"""Turn collector events into sessions and agent turns (技术方案 6.3).

All collectors (Claude hooks, Claude transcripts, Codex rollouts) report through
this module, so the turn rules live in one place:

  - a user prompt opens a turn; it also closes any still-open turn of the same
    session with end_reason=next_prompt
  - the same prompt reported twice (hook + transcript, or a re-read) is merged:
    same ext_id, or an open turn that started within DEDUP_WINDOW_MS
  - an end event (Stop / task_complete / turn_aborted / interrupt marker)
    closes the open turn with that ext_id, else the latest open turn
  - a turn never lasts longer than MAX_TURN_MS: a later end (or one never seen)
    closes it at start + MAX_TURN_MS with end_reason=timeout
"""
from __future__ import annotations

import sqlite3

from attn import resolver

DEDUP_WINDOW_MS = 5_000
MAX_TURN_MS = 60 * 60_000
END_REASONS = frozenset({"complete", "interrupted", "next_prompt", "timeout"})
TOOLS = frozenset({"claude", "codex"})


class Ingest:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._resolver = resolver.Resolver(conn)

    # ------------------------------------------------------------ sessions

    def touch(self, tool: str, session_id: str, ts: int, cwd: str | None = None,
              title: str | None = None) -> None:
        """Create or update a session. The first known cwd is kept; the latest title wins."""
        if tool not in TOOLS:
            raise ValueError(f"unknown tool: {tool!r}")
        row = self._conn.execute("SELECT cwd, project_id FROM sessions WHERE id = ?",
                                 (session_id,)).fetchone()
        if row is None:
            project_id = self._resolve(cwd)
            with self._conn:
                self._conn.execute(
                    "INSERT INTO sessions (id, tool, project_id, cwd, title, started_at, "
                    "last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (session_id, tool, project_id, cwd, title, ts, ts))
            return
        new_cwd = row["cwd"] or cwd
        project_id = row["project_id"]
        if project_id is None and new_cwd:
            project_id = self._resolve(new_cwd)
        with self._conn:
            self._conn.execute(
                "UPDATE sessions SET cwd = ?, project_id = ?, title = COALESCE(?, title), "
                "started_at = MIN(started_at, ?), last_seen_at = MAX(last_seen_at, ?) "
                "WHERE id = ?", (new_cwd, project_id, title, ts, ts, session_id))

    def _resolve(self, cwd: str | None) -> int | None:
        return self._resolver.resolve(cwd).project_id if cwd else None

    def retry_unresolved(self) -> int:
        """Resolve sessions whose cwd could not be resolved before (e.g. git was down)."""
        rows = self._conn.execute(
            "SELECT id, cwd FROM sessions WHERE project_id IS NULL AND cwd IS NOT NULL").fetchall()
        fixed = 0
        for r in rows:
            project_id = self._resolve(r["cwd"])
            if project_id is not None:
                with self._conn:
                    self._conn.execute("UPDATE sessions SET project_id = ? WHERE id = ?",
                                       (project_id, r["id"]))
                fixed += 1
        return fixed

    # ------------------------------------------------------------ turns

    def _open_turns(self, session_id: str) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT id, started_at, ext_id FROM agent_turns WHERE session_id = ? "
            "AND ended_at IS NULL ORDER BY started_at DESC", (session_id,)).fetchall()

    def prompt(self, tool: str, session_id: str, ts: int, ext_id: str | None = None,
               cwd: str | None = None, only_if_idle: bool = False) -> bool:
        """A user message at `ts`. Returns True if a new turn was opened.

        only_if_idle: open a turn only if the session has no open turn (used for
        messages queued while the agent is still working).
        """
        self.touch(tool, session_id, ts, cwd=cwd)
        if ext_id and self._conn.execute(
                "SELECT 1 FROM agent_turns WHERE session_id = ? AND ext_id = ?",
                (session_id, ext_id)).fetchone():
            return False
        if ext_id is None and self._conn.execute(
                "SELECT 1 FROM agent_turns WHERE session_id = ? AND started_at = ?",
                (session_id, ts)).fetchone():
            return False  # same line read again (e.g. after a crash mid-file)
        open_turns = self._open_turns(session_id)
        for t in open_turns:
            if abs(ts - t["started_at"]) > DEDUP_WINDOW_MS:
                continue
            if ext_id and t["ext_id"] and ext_id != t["ext_id"]:
                continue  # two different prompts that happen to be close in time
            if ext_id and not t["ext_id"]:
                with self._conn:
                    self._conn.execute("UPDATE agent_turns SET ext_id = ? WHERE id = ?",
                                       (ext_id, t["id"]))
            return False
        if only_if_idle and open_turns:
            return False
        with self._conn:
            for t in open_turns:
                if t["started_at"] < ts:
                    self._close(t, ts, "next_prompt")
            self._conn.execute(
                "INSERT INTO agent_turns (session_id, started_at, ext_id) VALUES (?, ?, ?)",
                (session_id, ts, ext_id))
        return True

    def turn_end(self, tool: str, session_id: str, ts: int, reason: str,
                 ext_id: str | None = None) -> bool:
        """Agent finished (or was interrupted) at `ts`. Returns True if a turn was closed."""
        if reason not in END_REASONS:
            raise ValueError(f"unknown end reason: {reason!r}")
        self.touch(tool, session_id, ts)
        open_turns = [t for t in self._open_turns(session_id) if t["started_at"] <= ts]
        if not open_turns:
            return False
        target = next((t for t in open_turns if ext_id and t["ext_id"] == ext_id), None)
        if target is None:
            # an end whose id we don't know: only safe when there is no ambiguity
            if ext_id and len(open_turns) > 1:
                return False
            target = open_turns[0]
        with self._conn:
            self._close(target, ts, reason)
        return True

    def _close(self, turn: sqlite3.Row, ts: int, reason: str) -> None:
        """Close a turn at `ts`, capped at MAX_TURN_MS after it started (reason=timeout)."""
        if ts - turn["started_at"] > MAX_TURN_MS:
            ts, reason = turn["started_at"] + MAX_TURN_MS, "timeout"
        self._conn.execute("UPDATE agent_turns SET ended_at = ?, end_reason = ? WHERE id = ?",
                           (ts, reason, turn["id"]))

    # ------------------------------------------------------------ messages and output (M1)

    def user_message(self, tool: str, session_id: str, ts: int, text: str | None, chars: int,
                     ext_id: str | None = None) -> bool:
        """The user's own message. The same (session, ts) is stored once. Returns True if new."""
        self.touch(tool, session_id, ts)
        with self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO user_messages (session_id, ts, text, chars, ext_id) "
                "VALUES (?, ?, ?, ?, ?)", (session_id, ts, text, max(0, chars), ext_id))
        return cur.rowcount == 1

    def record_output(self, session_id: str, ts: int, chars: int, ext_id: str | None = None,
                      mode: str = "set", fallback: bool = True) -> bool:
        """Length of the agent's answer for a turn (never its text).

        The turn is the one with `ext_id`, else (if `fallback`) the latest turn that
        started at or before `ts`. Codex passes fallback=False: its non-user turns
        (guardian_review, heartbeats) are not recorded, and their output must not
        land on a neighbouring user turn. mode: set = replace, add = accumulate (Codex streams several
        final_answer items), default = only if nothing was recorded yet.
        """
        if mode not in ("set", "add", "default"):
            raise ValueError(f"unknown output mode: {mode!r}")
        row = None
        if ext_id:
            row = self._conn.execute("SELECT id FROM agent_turns WHERE session_id = ? AND ext_id = ?",
                                     (session_id, ext_id)).fetchone()
        if row is None and (fallback or not ext_id):
            row = self._conn.execute(
                "SELECT id FROM agent_turns WHERE session_id = ? AND started_at <= ? "
                "ORDER BY started_at DESC LIMIT 1", (session_id, ts)).fetchone()
        if row is None:
            return False
        expr = {"set": "?", "add": "COALESCE(output_chars, 0) + ?",
                "default": "COALESCE(output_chars, ?)"}[mode]
        with self._conn:
            self._conn.execute(f"UPDATE agent_turns SET output_chars = {expr} WHERE id = ?",
                               (max(0, chars), row["id"]))
        return True

    # ------------------------------------------------------------ waiting for the user (line states)

    def _open_turn_at(self, session_id: str, ts: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT id FROM agent_turns WHERE session_id = ? AND ended_at IS NULL AND started_at <= ? "
            "ORDER BY started_at DESC LIMIT 1", (session_id, ts)).fetchone()

    def wait_start(self, tool: str, session_id: str, ts: int) -> bool:
        """The agent stopped to ask the user (e.g. a permission prompt) at `ts`.
        Marks the open turn; returns False if there is none."""
        self.touch(tool, session_id, ts)
        row = self._open_turn_at(session_id, ts)
        if row is None:
            return False
        with self._conn:
            self._conn.execute("UPDATE agent_turns SET wait_at = MAX(COALESCE(wait_at, 0), ?) WHERE id = ?",
                               (ts, row["id"]))
        return True

    def resumed(self, session_id: str, ts: int) -> bool:
        """The agent went on working at `ts` (e.g. a tool result was written).
        Stored as a time, not by clearing wait_at, so the order in which sources
        are read does not matter: the turn waits iff wait_at > resumed_at."""
        row = self._open_turn_at(session_id, ts)
        if row is None:
            return False
        with self._conn:
            self._conn.execute(
                "UPDATE agent_turns SET resumed_at = MAX(COALESCE(resumed_at, 0), ?) WHERE id = ?",
                (ts, row["id"]))
        return True

    def session_end(self, tool: str, session_id: str, ts: int) -> None:
        """The session closed; a turn still open was cut short."""
        self.turn_end(tool, session_id, ts, "interrupted")

    def expire(self, now: int) -> int:
        """Close turns open longer than MAX_TURN_MS (end_reason=timeout)."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE agent_turns SET ended_at = started_at + ?, end_reason = 'timeout' "
                "WHERE ended_at IS NULL AND started_at + ? <= ?",
                (MAX_TURN_MS, MAX_TURN_MS, now))
        return cur.rowcount
