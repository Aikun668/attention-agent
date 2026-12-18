"""Match foreground samples to sessions/projects and merge them into focus segments (技术方案 6.1).

Matcher.match(sample) -> Match, in this order:
  1. idle >= threshold                       -> idle
  2. terminal: title (status prefix stripped) equals a Claude session title -> that session
     title has a Claude status prefix but no match -> latest prompted Claude session (project level)
     otherwise                               -> outside
  3. Codex Desktop                           -> latest prompted Codex session (project level)
  4. VS Code / Qoder                         -> project whose root folder name matches the title
  5. anything else                           -> outside

SegmentBuilder turns 1-second samples into focus_segments rows:
  - consecutive samples with the same Match extend one segment
  - a segment shorter than MIN_SEGMENT_MS is merged into the previous one
  - a gap between samples longer than MAX_GAP_MS (sleep, shutdown) ends the
    segment at the last sample
  - the open segment is written / updated on checkpoint() so a crash loses at
    most one checkpoint interval
"""
from __future__ import annotations

import ntpath
import sqlite3
from dataclasses import dataclass

from attn import config, foreground
from attn.foreground import Sample

IDLE_THRESHOLD_S = config.DEFAULT_IDLE_S
MIN_SEGMENT_MS = 5_000
MAX_GAP_MS = 5_000
SAMPLE_MS = 1_000


@dataclass(frozen=True)
class Match:
    kind: str  # engaged | idle | outside
    app: str
    session_id: str | None = None
    project_id: int | None = None
    match_level: str | None = None  # session | project | app

    def key(self) -> tuple:
        return (self.kind, self.app, self.session_id, self.project_id, self.match_level)


class Matcher:
    def __init__(self, conn: sqlite3.Connection, idle_threshold_s: float | None = None) -> None:
        """A given idle_threshold_s is fixed; None follows attn.config, re-read on refresh()."""
        self._conn = conn
        self._fixed_idle = idle_threshold_s
        self._idle: float = (idle_threshold_s if idle_threshold_s is not None
                             else config.idle_threshold_s())
        self._titles: dict[str, tuple[str, int | None]] = {}
        self._folders: dict[str, int] = {}
        self.refresh()

    def refresh(self) -> None:
        """Reload Claude session titles, project folder names and the idle threshold
        (call every few seconds)."""
        if self._fixed_idle is None:
            self._idle = config.idle_threshold_s()
        titles: dict[str, tuple[str, int | None]] = {}
        rows = self._conn.execute(
            "SELECT s.id, s.title, s.project_id, COALESCE(MAX(t.started_at), s.last_seen_at) AS act "
            "FROM sessions s LEFT JOIN agent_turns t ON t.session_id = s.id "
            "WHERE s.tool = 'claude' AND s.title IS NOT NULL GROUP BY s.id ORDER BY act")
        for r in rows:  # ordered by activity: for duplicate titles the latest session wins
            titles[r["title"].strip()] = (r["id"], r["project_id"])
        self._titles = titles
        folders: dict[str, int] = {}
        for r in self._conn.execute("SELECT id, root_path FROM projects WHERE root_path IS NOT NULL "
                                    "AND kind = 'normal' ORDER BY id"):
            folders.setdefault(ntpath.basename(r["root_path"]).lower(), r["id"])
        self._folders = folders

    @property
    def idle_threshold_s(self) -> float:
        return self._idle

    def _latest_session(self, tool: str) -> tuple[str, int | None] | None:
        row = self._conn.execute(
            "SELECT s.id, s.project_id FROM agent_turns t JOIN sessions s ON s.id = t.session_id "
            "WHERE s.tool = ? ORDER BY t.started_at DESC LIMIT 1", (tool,)).fetchone()
        return (row["id"], row["project_id"]) if row else None

    def match(self, s: Sample) -> Match:
        if s.idle_s >= self._idle:
            return Match("idle", s.app)
        kind = foreground.app_kind(s.app)
        if kind == "terminal":
            return self._terminal(s)
        if kind == "codex":
            latest = self._latest_session("codex")
            if latest:
                return Match("engaged", s.app, latest[0], latest[1], "project")
            return Match("engaged", s.app, match_level="app")
        if kind == "editor":
            folder = foreground.editor_folder(s.title)
            project = self._folders.get(folder.lower()) if folder else None
            if project is not None:
                return Match("engaged", s.app, None, project, "project")
        return Match("outside", s.app)

    def _terminal(self, s: Sample) -> Match:
        hit = self._titles.get(foreground.strip_status(s.title))
        if hit:
            return Match("engaged", s.app, hit[0], hit[1], "session")
        if foreground.has_claude_status(s.title):
            latest = self._latest_session("claude")
            if latest:
                return Match("engaged", s.app, latest[0], latest[1], "project")
            return Match("engaged", s.app, match_level="app")
        return Match("outside", s.app)


@dataclass
class _Seg:
    match: Match
    start: int
    end: int  # exclusive: last sample ts + SAMPLE_MS
    row_id: int | None = None

    @property
    def duration(self) -> int:
        return self.end - self.start


class SegmentBuilder:
    def __init__(self, conn: sqlite3.Connection, matcher: Matcher | None = None) -> None:
        self._conn = conn
        self.matcher = matcher or Matcher(conn)
        self._prev: _Seg | None = None  # settled, may still absorb a short successor
        self._cur: _Seg | None = None

    def add(self, sample: Sample | None) -> Match | None:
        """Add one sample; returns what it matched (None for a missing sample)."""
        if sample is None:
            return None
        m = self.matcher.match(sample)
        cur = self._cur
        if cur is not None and sample.ts - (cur.end - SAMPLE_MS) > MAX_GAP_MS:
            self._close_current()
            cur = None
        if cur is not None and cur.match.key() == m.key():
            cur.end = sample.ts + SAMPLE_MS
            return m
        if cur is not None:
            self._close_current()
        if self._prev is not None and self._prev.match.key() == m.key() \
                and sample.ts - self._prev.end <= MAX_GAP_MS:
            # A -> blip -> A: the blip was folded into A, so A simply continues
            self._cur, self._prev = self._prev, None
            self._cur.end = sample.ts + SAMPLE_MS
            return m
        self._cur = _Seg(m, sample.ts, sample.ts + SAMPLE_MS)
        return m

    def _close_current(self) -> None:
        cur, self._cur = self._cur, None
        if cur is None:
            return
        prev = self._prev
        if cur.duration < MIN_SEGMENT_MS and prev is not None and cur.start - prev.end <= MAX_GAP_MS:
            prev.end = cur.end  # too short to count as a switch: fold into previous
            return
        if prev is not None:
            self._write(prev)
        self._prev = cur

    def checkpoint(self) -> None:
        """Persist everything that is settled, and the open segment if it is long enough."""
        if self._prev is not None:
            self._write(self._prev)
        if self._cur is not None and self._cur.duration >= MIN_SEGMENT_MS:
            self._write(self._cur)

    def flush(self, now: int) -> None:
        """Close everything (daemon shutdown, pause, end of a test)."""
        if self._cur is not None:
            self._cur.end = min(self._cur.end, max(now, self._cur.start + SAMPLE_MS))
        self._close_current()
        if self._prev is not None:
            self._write(self._prev)
            self._prev = None

    def _write(self, seg: _Seg) -> None:
        m = seg.match
        with self._conn:
            if seg.row_id is None:
                cur = self._conn.execute(
                    "INSERT INTO focus_segments (started_at, ended_at, kind, app, session_id, "
                    "project_id, match_level) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (seg.start, seg.end, m.kind, m.app or None, m.session_id, m.project_id,
                     m.match_level))
                seg.row_id = cur.lastrowid
            else:
                self._conn.execute("UPDATE focus_segments SET ended_at = ? WHERE id = ?",
                                   (seg.end, seg.row_id))
