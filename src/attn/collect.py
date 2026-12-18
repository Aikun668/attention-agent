"""Collection loop body: poll every source once, then housekeeping.

attnd calls `CollectorSet.run_once()` every few seconds on its own thread with
its own connection, and `skip_pending()` instead while monitoring is paused.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from attn import gitwatch, store
from attn.collectors.claude_hooks import ClaudeHookCollector
from attn.collectors.claude_transcripts import ClaudeTranscriptCollector
from attn.collectors.codex import CodexCollector
from attn.ingest import Ingest

log = logging.getLogger(__name__)

TITLE_REFRESH_EVERY = 12  # Codex titles live in sqlite; copying it every poll is wasteful
GIT_EVERY = 12  # polls between git checks: about a minute at attnd's 5 s interval (验收 A5)


@dataclass(frozen=True)
class PollResult:
    hooks: int
    transcripts: int
    codex: int
    expired: int
    resolved: int
    git: int = 0


class CollectorSet:
    def __init__(self, conn: sqlite3.Connection, backfill: bool = False,
                 claude_projects_dir: Path | None = None, codex_dir: Path | None = None,
                 history_cutoff: float | None = None) -> None:
        self._conn = conn
        self.ingest = Ingest(conn)
        self.hooks = ClaudeHookCollector(conn, self.ingest)
        self.transcripts = ClaudeTranscriptCollector(conn, self.ingest, claude_projects_dir, backfill,
                                                     history_cutoff)
        self.codex = CodexCollector(conn, self.ingest, codex_dir, backfill, history_cutoff)
        self.git = gitwatch.GitWatcher(conn, since_ms=store.day_bounds(store.day_of(store.now_ms()))[0])
        self._polls = 0

    def run_once(self, now: int | None = None) -> PollResult:
        """One pass over every source. A failing source is logged and skipped."""
        now = store.now_ms() if now is None else now
        refresh_titles = self._polls % TITLE_REFRESH_EVERY == 0
        check_git = self._polls % GIT_EVERY == 0
        self._polls += 1
        counts = [self._safe("hooks", self.hooks.poll),
                  self._safe("transcripts", self.transcripts.poll),
                  self._safe("codex", lambda: self.codex.poll(titles=refresh_titles))]
        expired = self._safe("expire", lambda: self.ingest.expire(now))
        resolved = self._safe("retry", self.ingest.retry_unresolved)
        git = self._safe("git", lambda: self.git.poll(now)) if check_git else 0
        return PollResult(*counts, expired, resolved, git)

    def skip_pending(self) -> int:
        """Move transcripts and rollouts to their current end without reading them
        (pause, 验收 D3). The hook inbox is left alone: attn-hook writes nothing
        while paused, so whatever is in it was written before the pause."""
        return (self._safe("skip transcripts", self.transcripts.skip_pending)
                + self._safe("skip codex", self.codex.skip_pending))

    @staticmethod
    def _safe(name: str, fn) -> int:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - one bad source must not stop the loop
            log.warning("collector %s failed: %s", name, type(exc).__name__)
            return 0
