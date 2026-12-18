"""First-run import of known projects from local Claude Code and Codex history.

Sources (only directory fields are read):
  - ~/.claude.json           keys of "projects"
  - ~/.claude/history.jsonl  "project" field; display / pastedContents are dropped
                             while decoding and never kept
  - ~/.codex/state_N.sqlite  threads.cwd of user threads, read from a temp copy
"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from attn import codex_state, resolver

log = logging.getLogger(__name__)



@dataclass(frozen=True)
class ImportSources:
    claude_json: Path
    claude_history: Path
    codex_dir: Path


@dataclass(frozen=True)
class ImportReport:
    cwds_by_source: dict[str, int]
    distinct_cwds: int
    by_method: dict[str, int]
    unresolved: int  # directory no longer exists
    git_failed: int  # git could not answer; imported as a dir project, retried later
    projects_created: int
    projects_total: int


def default_sources(home: Path | None = None) -> ImportSources:
    h = home or Path.home()
    return ImportSources(h / ".claude.json", h / ".claude" / "history.jsonl", h / ".codex")


# ---------------------------------------------------------------- readers

def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if isinstance(i, str) and i.strip()))


def read_claude_json_projects(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("cannot read %s: %s", path.name, type(exc).__name__)
        return []
    projects = data.get("projects") if isinstance(data, dict) else None
    return _unique(list(projects)) if isinstance(projects, dict) else []


def _only_project(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # object_pairs_hook: keep the directory field, drop everything else while decoding
    return {k: v for k, v in pairs if k == "project"}


def read_claude_history_projects(path: Path) -> list[str]:
    if not path.is_file():
        return []
    found: list[str] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line, object_pairs_hook=_only_project)
                except ValueError:
                    continue
                if isinstance(rec, dict) and isinstance(rec.get("project"), str):
                    found.append(rec["project"])
    except OSError as exc:
        log.warning("cannot read %s: %s", path.name, type(exc).__name__)
        return []
    return _unique(found)


def read_codex_thread_cwds(codex_dir: Path) -> list[str]:
    """Distinct cwd of user threads, read from a private copy of state_N.sqlite."""
    with codex_state.snapshot(codex_dir) as con:
        if con is None:
            return []
        try:
            cols = codex_state.table_columns(con, "threads")
            sql = "SELECT DISTINCT cwd FROM threads WHERE cwd IS NOT NULL"
            if "thread_source" in cols:
                sql += " AND (thread_source = 'user' OR thread_source IS NULL)"
            return _unique([r[0] for r in con.execute(sql)])
        except sqlite3.Error as exc:
            log.warning("cannot query codex threads: %s", type(exc).__name__)
            return []


# ---------------------------------------------------------------- import

def collect_cwds(sources: ImportSources) -> dict[str, list[str]]:
    return {
        "claude_json": read_claude_json_projects(sources.claude_json),
        "claude_history": read_claude_history_projects(sources.claude_history),
        "codex": read_codex_thread_cwds(sources.codex_dir),
    }


def run_import(conn: sqlite3.Connection, sources: ImportSources) -> ImportReport:
    """Resolve every historical cwd; new projects get source=imported. Idempotent."""
    by_source = collect_cwds(sources)
    distinct: dict[str, str] = {}
    for cwds in by_source.values():
        for cwd in cwds:
            distinct.setdefault(resolver.normalize_path(cwd), cwd)

    before = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    res = resolver.Resolver(conn, default_source="imported")
    methods: Counter[str] = Counter()
    unresolved = git_failed = 0
    for cwd in distinct.values():
        r = res.resolve(cwd, git_failure="dir")
        if r.unresolved:
            unresolved += 1
            continue
        methods[r.method] += 1
        git_failed += r.git_failed
    after = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]

    return ImportReport(
        cwds_by_source={k: len(v) for k, v in by_source.items()},
        distinct_cwds=len(distinct),
        by_method=dict(methods),
        unresolved=unresolved,
        git_failed=git_failed,
        projects_created=after - before,
        projects_total=after,
    )
