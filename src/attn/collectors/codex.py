"""Read Codex rollouts (~/.codex/sessions/**/rollout-*.jsonl) and thread titles.

Used records (技术方案 4):
  - session_meta   (first line)  -> session id, cwd, thread_source (user threads only)
  - task_started                 -> user prompt, if turn_trigger is a user source
  - task_complete / turn_aborted -> turn end; last_agent_message only as a length
  - item_completed UserMessage   -> the user's message text (M1)
  - item_completed AgentMessage  -> length of final_answer items, never their text (M1)

Rollout lines carry instructions and conversation text; only the fields above
are read. The session id and cwd of each file are remembered in memory so an
appended file does not need its (large) first line decoded again; after a
restart the first line is decoded once more.
"""
from __future__ import annotations

import html
import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from attn import codex_state
from attn.collectors.base import LineReader, epoch_to_ms, iso_to_ms
from attn.ingest import Ingest
from attn.text import count_chars

log = logging.getLogger(__name__)

SOURCE = "codex_rollouts"
TOOL = "codex"
USER_TRIGGERS = frozenset({"composer", "edit_user_message", "resume_interrupted_task",
                           "send_user_message_async_question", "app_tool_send_message"})
MARKERS = ('"task_started"', '"task_complete"', '"turn_aborted"', '"UserMessage"', '"AgentMessage"')
MAX_META_LINE_BYTES = 64 * 1024 * 1024
META_SEARCH_LINES = 20
LEGACY_TITLE_LIMIT = 80


def default_codex_dir() -> Path:
    return Path.home() / ".codex"


@dataclass(frozen=True)
class RolloutMeta:
    session_id: str
    cwd: str | None
    is_user: bool


def _meta_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keep = {"type", "payload", "id", "cwd", "thread_source", "source", "timestamp"}
    return {k: v for k, v in pairs if k in keep}


def _parse_meta(raw: bytes) -> RolloutMeta | None:
    try:
        rec = json.loads(raw.decode("utf-8", errors="replace"), object_pairs_hook=_meta_fields)
    except ValueError:
        return None
    if not isinstance(rec, dict) or rec.get("type") != "session_meta":
        return None
    p = rec.get("payload")
    if not isinstance(p, dict) or not isinstance(p.get("id"), str):
        return None
    thread_source = p.get("thread_source")
    source = p.get("source")
    if thread_source is not None:
        is_user = thread_source == "user"
    else:  # older rollouts: subagent threads have a dict source
        is_user = not isinstance(source, dict)
    cwd = p.get("cwd") if isinstance(p.get("cwd"), str) else None
    return RolloutMeta(p["id"], cwd, is_user)


def read_meta(path: Path) -> RolloutMeta | None:
    """session_meta from the first META_SEARCH_LINES complete lines, or None if it is
    not there (yet). Only complete lines are considered: a first line that is still
    being written yields None and is retried on the next poll."""
    try:
        with open(path, "rb") as fh:
            for _ in range(META_SEARCH_LINES):
                raw = fh.readline(MAX_META_LINE_BYTES)
                if not raw or not raw.endswith(b"\n"):
                    return None
                if b'"session_meta"' in raw:
                    meta = _parse_meta(raw)
                    if meta is not None:
                        return meta
    except OSError:
        return None
    return None


def _display_name(name: object, title: object) -> str | None:
    # Desktop stores the sidebar name in "name". "title" can be the entire
    # first prompt, including pasted markup. Only accept plain legacy labels.
    if isinstance(name, str) and name.strip():
        return name.strip()
    if (isinstance(title, str) and len(title) <= LEGACY_TITLE_LIMIT
            and title.isprintable() and html.unescape(title) == title):
        return title.strip() or None
    return None


def read_thread_titles(codex_dir: Path) -> dict[str, str | None]:
    """A present but unnamed thread clears a stale label. A missing snapshot never does."""
    with codex_state.snapshot(codex_dir) as con:
        if con is None:
            return {}
        try:
            cols = codex_state.table_columns(con, "threads")
            if "id" not in cols or cols.isdisjoint({"name", "title"}):
                return {}
            name = "NULLIF(trim(name, char(9,10,13,32)), '')" if "name" in cols else "NULL"
            # Avoid fetching prompt text when the sidebar already has a name.
            fallback = f"substr(title, 1, {LEGACY_TITLE_LIMIT + 1})" if "title" in cols else "NULL"
            rows = con.execute(f"SELECT id, {name}, CASE WHEN {name} IS NULL THEN {fallback} END "
                               "FROM threads")
            return {sid: _display_name(n, t) for sid, n, t in rows if isinstance(sid, str)}
        except sqlite3.Error as exc:
            log.warning("cannot read codex titles: %s", type(exc).__name__)
            return {}


class CodexCollector:
    def __init__(self, conn: sqlite3.Connection, ingest: Ingest,
                 codex_dir: Path | None = None, backfill: bool = False,
                 history_cutoff: float | None = None) -> None:
        self._conn = conn
        self._ingest = ingest
        self._reader = LineReader(conn, SOURCE)
        self._dir = codex_dir or default_codex_dir()
        self._backfill = backfill
        self._meta: dict[Path, RolloutMeta] = {}  # only successful reads are cached
        self._index_stamp: tuple[int, int] | None = None
        self._cutoff = time.time() if history_cutoff is None else history_cutoff  # without backfill, files last written before this are history

    def _files(self) -> list[Path]:
        sessions = self._dir / "sessions"
        if not sessions.is_dir():
            return []
        return [p for p in sessions.rglob("rollout-*.jsonl") if p.is_file()]

    def _meta_for(self, path: Path) -> RolloutMeta | None:
        meta = self._meta.get(path)
        if meta is None:
            meta = read_meta(path)
            if meta is not None:
                self._meta[path] = meta
        return meta

    def _is_history(self, path: Path) -> bool:
        try:
            return path.stat().st_mtime < self._cutoff
        except OSError:
            return True

    def poll(self, titles: bool = False) -> int:
        applied = 0
        for path in self._files():
            if not self._reader.has_new_data(path):
                continue
            first_time = self._reader.offset(path) is None
            meta = self._meta_for(path)
            if meta is None:
                continue  # session_meta not written yet: retry next poll, offset untouched
            if not meta.is_user:
                self._reader.skip_to_end(path)
                continue
            if first_time:
                self._ingest.touch(TOOL, meta.session_id, self._mtime_ms(path), cwd=meta.cwd)
                if not self._backfill and self._is_history(path):
                    self._reader.skip_to_end(path)
                    continue
                titles = True
            for line in self._reader.read(path, markers=MARKERS):
                applied += self._apply_line(line, meta)
        # A sidebar rename does not append a turn. Check only the index's
        # file metadata here, keeping the periodic SQLite refresh as backup.
        try:
            stat = (self._dir / "session_index.jsonl").stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        if titles or stamp != self._index_stamp:
            self.refresh_titles()
            self._index_stamp = stamp
        return applied

    def skip_pending(self) -> int:
        """Treat everything written so far as read, without reading it (pause)."""
        return self._reader.skip_all(self._files())

    def refresh_titles(self) -> int:
        known = dict(self._conn.execute("SELECT id, title FROM sessions WHERE tool = 'codex'"))
        if not known:
            return 0
        titles = read_thread_titles(self._dir)
        updates = [(t, sid) for sid, t in titles.items() if sid in known and t != known[sid]]
        if not updates:
            return 0
        with self._conn:
            cur = self._conn.executemany("UPDATE sessions SET title = ? WHERE id = ? AND tool = 'codex'",
                                         updates)
        return cur.rowcount

    @staticmethod
    def _mtime_ms(path: Path) -> int:
        try:
            return int(path.stat().st_mtime * 1000)
        except OSError:
            return 0

    def _apply_line(self, line: str, meta: RolloutMeta) -> int:
        try:
            rec = json.loads(line)
        except ValueError:
            return 0
        if not isinstance(rec, dict) or rec.get("type") != "event_msg":
            return 0
        p = rec.get("payload")
        if not isinstance(p, dict):
            return 0
        kind = p.get("type")
        turn = p.get("turn_id") if isinstance(p.get("turn_id"), str) else None
        rec_ts = iso_to_ms(rec.get("timestamp"))
        if kind == "task_started":
            attribution = p.get("turn_attribution")
            trigger = attribution.get("turn_trigger") if isinstance(attribution, dict) else None
            if trigger is not None and trigger not in USER_TRIGGERS:
                return 0
            ts = epoch_to_ms(p.get("started_at")) or rec_ts
            if ts is None:
                return 0
            self._ingest.prompt(TOOL, meta.session_id, ts, ext_id=turn, cwd=meta.cwd)
            return 1
        if kind in ("task_complete", "turn_aborted"):
            ts = epoch_to_ms(p.get("completed_at")) or rec_ts
            if ts is None:
                return 0
            reason = "complete" if kind == "task_complete" else "interrupted"
            closed = self._ingest.turn_end(TOOL, meta.session_id, ts, reason, ext_id=turn)
            last = p.get("last_agent_message")
            if kind == "task_complete" and turn and isinstance(last, str):
                self._ingest.record_output(meta.session_id, ts, count_chars(last), ext_id=turn,
                                           mode="default", fallback=False)
            return int(closed)
        if kind == "item_completed":
            return self._apply_item(p, turn, rec_ts, meta)
        return 0

    def _apply_item(self, p: dict, turn: str | None, rec_ts: int | None, meta: RolloutMeta) -> int:
        item = p.get("item")
        if not isinstance(item, dict):
            return 0
        ts = _int(p.get("completed_at_ms")) or _int(p.get("started_at_ms")) or rec_ts
        if ts is None:
            return 0
        kind = item.get("type")
        if kind == "UserMessage":
            body = _item_text(item)
            if body is None:
                return 0
            return int(self._ingest.user_message(TOOL, meta.session_id, ts, body, count_chars(body),
                                                 ext_id=turn))
        if kind == "AgentMessage" and item.get("phase") == "final_answer" and turn:
            body = _item_text(item)
            if body is None:
                return 0
            return int(self._ingest.record_output(meta.session_id, ts, count_chars(body), ext_id=turn,
                                                  mode="add", fallback=False))
        return 0


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _item_text(item: dict) -> str | None:
    """Joined text of an item's content parts, or None if there is none."""
    content = item.get("content")
    if not isinstance(content, list):
        return None
    parts = [c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)]
    return "".join(parts) if parts else None
