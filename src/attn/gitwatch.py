"""Project events from git (技术方案 4, 验收 A5): commits and working-tree changes.

attnd's collector calls GitWatcher.poll() about once a minute. Scanned projects are
normal projects that are either newly seen or have had a project_event, both within
ACTIVE_WINDOW_MS; older or now-defunct roots (e.g. a one-off history import whose path
sits on an unmounted drive or a stopped WSL distro) drop out of the scan entirely, so a
slow or missing root is never even probed. Within that scope, for every root that is
still an existing directory:

  commit  `git log --all --since` -> one row per commit hash (UNIQUE, so re-reading
          the same window is harmless); ts = committer time, summary = first line
  dirty   `git status --porcelain` -> a row only when the number of changed files
          differs from the last poll; summary = that number. A clean tree on the
          first poll is not reported.

The commit window starts at `since_ms` (attnd passes the start of the current day)
and then follows the poll time minus OVERLAP_MS, so a commit whose time is a little
behind the clock is not missed. git failures skip the project for this poll.
"""
from __future__ import annotations

import logging
import sqlite3
import subprocess
from pathlib import Path

from attn import resolver

log = logging.getLogger(__name__)

SUMMARY_MAX = 200
MAX_COMMITS = 200
OVERLAP_MS = 2 * 60_000
ACTIVE_WINDOW_MS = 30 * 24 * 60 * 60_000  # 近一个月没活跃的普通项目不再扫（2026-12-19 补充）
_SEP = "\x1f"


def first_line(message: str) -> str:
    line = message.split("\n", 1)[0].strip()
    return line[:SUMMARY_MAX]


def _git(root: str, *args: str) -> str | None:
    try:
        result = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=resolver.GIT_TIMEOUT_S,
                                creationflags=resolver._NO_WINDOW, env=resolver._git_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.debug("git %s failed: %s", args[0], type(exc).__name__)
        return None
    return result.stdout if result.returncode == 0 else None


class GitWatcher:
    def __init__(self, conn: sqlite3.Connection, since_ms: int) -> None:
        self._conn = conn
        self._since: dict[int, int] = {}
        self._default_since = since_ms
        self._dirty: dict[int, int] = {}

    def _roots(self, now: int) -> list[tuple[int, str]]:
        """Normal projects in scope: first seen recently, or with a recent event —
        checked in SQL so a stale root's path is never even touched."""
        cutoff = now - ACTIVE_WINDOW_MS
        rows = self._conn.execute(
            "SELECT id, root_path FROM projects WHERE kind = 'normal' AND root_path IS NOT NULL "
            "AND (first_seen_at >= ? OR EXISTS ("
            "    SELECT 1 FROM project_events WHERE project_id = projects.id AND ts >= ?))",
            (cutoff, cutoff))
        return [(r["id"], r["root_path"]) for r in rows if Path(r["root_path"]).is_dir()]

    def poll(self, now: int) -> int:
        """Record new events. Returns the number of rows written."""
        written = 0
        for pid, root in self._roots(now):
            written += self._commits(pid, root, now) + self._worktree(pid, root, now)
        return written

    def _commits(self, pid: int, root: str, now: int) -> int:
        since = self._since.get(pid, self._default_since)
        window = [f"--since=@{since // 1000}"] if since > 0 else []  # git reads @0 as "nothing"
        out = _git(root, "log", "--all", *window, f"-n{MAX_COMMITS}", f"--format=%H{_SEP}%ct{_SEP}%s")
        if out is None:
            return 0
        self._since[pid] = max(since, now - OVERLAP_MS)
        written = 0
        with self._conn:
            for line in out.splitlines():
                parts = line.split(_SEP, 2)
                if len(parts) != 3 or not parts[1].isdigit():
                    continue
                sha, ct, subject = parts
                ts = int(ct) * 1000
                if ts < since:
                    continue
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO project_events (project_id, ts, kind, summary, ext_id) "
                    "VALUES (?, ?, 'commit', ?, ?)", (pid, ts, first_line(subject), sha))
                written += cur.rowcount
        return written

    def _worktree(self, pid: int, root: str, now: int) -> int:
        out = _git(root, "status", "--porcelain", "--untracked-files=normal")
        if out is None:
            return 0
        count = sum(1 for line in out.splitlines() if line.strip())
        last = self._dirty.get(pid)
        self._dirty[pid] = count
        if count == last or (last is None and count == 0):
            return 0
        with self._conn:
            self._conn.execute("INSERT INTO project_events (project_id, ts, kind, summary) "
                               "VALUES (?, ?, 'dirty', ?)", (pid, now, str(count)))
        return 1
