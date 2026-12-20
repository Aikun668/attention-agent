"""Match foreground samples to sessions/projects and merge them into focus segments (技术方案 6.1).

Matcher.match(sample) -> Match, in this order:
  1. idle >= threshold                       -> idle
  2. terminal: unique Claude title -> session; duplicates -> common project or app only
  3. Codex Desktop -> local route matched by thread id, never a recent prompt
  4. VS Code / Qoder                         -> project whose root folder name matches the title
  5. anything else                           -> outside

SegmentBuilder turns 1-second samples into focus_segments rows:
  - consecutive samples with the same Match extend one segment
  - a change ends the previous segment even during a short visit
  - a gap between samples longer than MAX_GAP_MS (sleep, shutdown) ends the
    segment at the last sample
  - the open segment is written / updated on checkpoint() so a crash loses at
    most one checkpoint interval
"""
from __future__ import annotations

import ntpath
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from attn import codex_state, config, foreground
from attn.foreground import Sample
from attn.ingest import Ingest

IDLE_THRESHOLD_S = config.DEFAULT_IDLE_S
MAX_GAP_MS = 5_000
SAMPLE_MS = 1_000


@dataclass(frozen=True)
class Match:
    kind: str  # engaged | idle | outside
    app: str
    session_id: str | None = None
    project_id: int | None = None
    match_level: str | None = None  # session | project | app
    source: str | None = None

    def key(self) -> tuple:
        return (self.kind, self.app, self.session_id, self.project_id, self.match_level)


class Matcher:
    def __init__(self, conn: sqlite3.Connection, idle_threshold_s: float | None = None,
                 codex_dir: Path | None = None) -> None:
        """A given idle_threshold_s is fixed; None follows attn.config, re-read on refresh()."""
        self._conn = conn
        self._codex_dir = codex_dir or Path.home() / ".codex"
        self._lookup_miss: tuple[str, int] | None = None
        self._fixed_idle = idle_threshold_s
        self._idle: float = (idle_threshold_s if idle_threshold_s is not None
                             else config.idle_threshold_s())
        self._titles: dict[str, list[tuple[str, int | None]]] = {}
        self._folders: dict[str, int] = {}
        self.refresh()

    def refresh(self) -> None:
        """Reload Claude session titles, project folder names and the idle threshold
        (call every few seconds)."""
        if self._fixed_idle is None:
            self._idle = config.idle_threshold_s()
        titles: dict[str, list[tuple[str, int | None]]] = {}
        rows = self._conn.execute(
            "SELECT id, title, project_id FROM sessions WHERE tool='claude' AND title IS NOT NULL")
        for r in rows:
            title = r["title"].strip()
            if title:
                titles.setdefault(title, []).append((r["id"], r["project_id"]))
        self._titles = titles
        folders: dict[str, int] = {}
        for r in self._conn.execute("SELECT id, root_path FROM projects WHERE root_path IS NOT NULL "
                                    "AND kind = 'normal' ORDER BY id"):
            folders.setdefault(ntpath.basename(r["root_path"]).lower(), r["id"])
        self._folders = folders

    @property
    def idle_threshold_s(self) -> float:
        return self._idle

    def _codex(self, s: Sample) -> Match:
        route = s.codex
        if not route or not route.session_id:
            return Match("engaged", s.app, match_level="app",
                         source=route.source if route else "route_unavailable")
        sid = route.session_id
        query = "SELECT project_id FROM sessions WHERE tool='codex' AND id=?"
        row = self._conn.execute(query, (sid,)).fetchone()
        # A local thread may be opened without sending a new prompt. Import only
        # its identity, never manufacture a user message or an agent turn.
        if row is None and (not self._lookup_miss or self._lookup_miss[0] != sid
                            or s.ts >= self._lookup_miss[1]):
            self._lookup_miss = (sid, s.ts + 15_000)
            meta = codex_state.local_thread(self._codex_dir, sid)
            if meta is not None:
                try:
                    Ingest(self._conn).touch("codex", sid, s.ts, cwd=meta[0], title=meta[1])
                except sqlite3.IntegrityError:
                    pass  # the rollout collector may have created the same row
                row = self._conn.execute(query, (sid,)).fetchone()
        if row is None:
            return Match("engaged", s.app, match_level="app", source="unknown_thread")
        return Match("engaged", s.app, sid, row["project_id"], "session", "codex_route")

    def match(self, s: Sample) -> Match:
        if s.idle_s >= self._idle:
            return Match("idle", s.app)
        return self.identify(s)

    def identify(self, s: Sample) -> Match:
        """Identify the visible target even when idle time isn't being credited."""
        kind = foreground.app_kind(s.app)
        if kind == "terminal":
            return self._terminal(s)
        if kind == "codex" or s.codex is not None:
            return self._codex(s)
        if kind == "editor":
            folder = foreground.editor_folder(s.title)
            project = self._folders.get(folder.lower()) if folder else None
            if project is not None:
                return Match("engaged", s.app, None, project, "project")
        return Match("outside", s.app)

    def _terminal(self, s: Sample) -> Match:
        hits = self._titles.get(foreground.strip_status(s.title), [])
        if len(hits) == 1:
            return Match("engaged", s.app, *hits[0], "session", "claude_title")
        if hits:
            projects = {p for _, p in hits}
            pid = projects.pop() if len(projects) == 1 else None
            return Match("engaged", s.app, None, pid, "project" if pid else "app", "claude_ambiguous")
        if foreground.has_claude_status(s.title):
            return Match("engaged", s.app, match_level="app", source="claude_unmatched")
        return Match("outside", s.app)


@dataclass
class _Seg:
    match: Match
    start: int
    end: int  # exclusive: last sample ts + SAMPLE_MS
    row_id: int | None = None


class SegmentBuilder:
    def __init__(self, conn: sqlite3.Connection, matcher: Matcher | None = None) -> None:
        self._conn = conn
        self.matcher = matcher or Matcher(conn)
        self._cur: _Seg | None = None

    @property
    def started_at(self) -> int | None:
        return self._cur.start if self._cur else None

    def add(self, sample: Sample | None) -> Match | None:
        """Add one sample; returns what it matched (None for a missing sample)."""
        if sample is None:
            return None
        m = self.matcher.match(sample)
        cur = self._cur
        if cur is not None:
            gap = sample.ts - (cur.end - SAMPLE_MS)
            if 0 <= gap <= MAX_GAP_MS and cur.match.key() == m.key():
                cur.end = sample.ts + SAMPLE_MS
                return m
            if 0 < gap <= MAX_GAP_MS:
                cur.end = sample.ts
            self._write(cur)
        self._cur = _Seg(m, sample.ts, sample.ts + SAMPLE_MS)
        return m

    def checkpoint(self) -> None:
        """Persist the open segment, including short visits."""
        if self._cur is not None:
            self._write(self._cur)

    def flush(self, now: int) -> None:
        """Close the current segment on shutdown or pause."""
        if self._cur is not None:
            self._cur.end = min(self._cur.end, max(now, self._cur.start + SAMPLE_MS))
            self._write(self._cur)
            self._cur = None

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
