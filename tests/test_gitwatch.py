"""Project events from git (验收 A5)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from attn import gitwatch, store
from tests.conftest import _git, requires_git


def events(conn: sqlite3.Connection, kind: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM project_events WHERE kind = ? ORDER BY ts, id", (kind,)).fetchall()


def project_for(conn: sqlite3.Connection, repo: Path) -> store.Project:
    return store.get_or_create_project(conn, str(repo), repo.name, "discovered")


@requires_git
def test_new_commit_recorded_once(conn, make_repo) -> None:
    repo = make_repo("r")
    p = project_for(conn, repo)
    w = gitwatch.GitWatcher(conn, since_ms=0)
    w.poll(now=store.now_ms())
    before = len(events(conn, "commit"))
    _git("commit", "-q", "--allow-empty", "-m", "feat: second\n\nbody text", cwd=repo)
    w.poll(now=store.now_ms())
    w.poll(now=store.now_ms())
    rows = events(conn, "commit")
    assert len(rows) == before + 1
    assert rows[-1]["summary"] == "feat: second" and rows[-1]["project_id"] == p.id
    assert rows[-1]["ext_id"] and len(rows[-1]["ext_id"]) == 40


@requires_git
def test_commits_before_since_ignored(conn, make_repo) -> None:
    repo = make_repo("r")
    project_for(conn, repo)
    gitwatch.GitWatcher(conn, since_ms=store.now_ms() + 3_600_000).poll(now=store.now_ms())
    assert events(conn, "commit") == []


@requires_git
def test_dirty_recorded_when_count_changes(conn, make_repo) -> None:
    repo = make_repo("r")
    project_for(conn, repo)
    w = gitwatch.GitWatcher(conn, since_ms=0)
    w.poll(now=1000)
    assert events(conn, "dirty") == []  # clean tree: nothing to report
    (repo / "a.txt").write_text("x", encoding="utf-8")
    w.poll(now=2000)
    w.poll(now=3000)  # unchanged
    (repo / "b.txt").write_text("x", encoding="utf-8")
    w.poll(now=4000)
    rows = events(conn, "dirty")
    assert [(r["ts"], r["summary"]) for r in rows] == [(2000, "1"), (4000, "2")]


@requires_git
def test_dirty_back_to_clean_recorded(conn, make_repo) -> None:
    repo = make_repo("r")
    project_for(conn, repo)
    w = gitwatch.GitWatcher(conn, since_ms=0)
    (repo / "a.txt").write_text("x", encoding="utf-8")
    w.poll(now=1000)
    (repo / "a.txt").unlink()
    w.poll(now=2000)
    assert [r["summary"] for r in events(conn, "dirty")] == ["1", "0"]


def test_missing_or_non_git_root_skipped(conn, tmp_path: Path) -> None:
    store.get_or_create_project(conn, str(tmp_path / "gone"), "gone", "discovered")
    plain = tmp_path / "plain"
    plain.mkdir()
    store.get_or_create_project(conn, str(plain), "plain", "discovered")
    store.scratch_project(conn)
    assert gitwatch.GitWatcher(conn, since_ms=0).poll(now=1000) == 0
    assert conn.execute("SELECT COUNT(*) FROM project_events").fetchone()[0] == 0


def test_git_failure_does_not_raise(conn, tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    store.get_or_create_project(conn, str(repo), "r", "discovered")

    def boom(*a, **kw):
        raise OSError("no git")

    monkeypatch.setattr(gitwatch.subprocess, "run", boom)
    assert gitwatch.GitWatcher(conn, since_ms=0).poll(now=1000) == 0


def test_long_summary_cut() -> None:
    assert len(gitwatch.first_line("x" * 1000)) == gitwatch.SUMMARY_MAX
    assert gitwatch.first_line("a\nb") == "a"


def test_stale_project_not_scanned(conn, make_repo) -> None:
    """A project untouched for over a month (old first_seen_at, no recent event) is out
    of scope: poll must not report any events for it, however stale the root is."""
    repo = make_repo("r")
    project_for(conn, repo)
    stale = store.now_ms() - gitwatch.ACTIVE_WINDOW_MS - 1
    with conn:
        conn.execute("UPDATE projects SET first_seen_at = ? WHERE root_path = ?", (stale, str(repo)))
    assert gitwatch.GitWatcher(conn, since_ms=0).poll(now=store.now_ms()) == 0
    assert conn.execute("SELECT COUNT(*) FROM project_events").fetchone()[0] == 0


@requires_git
def test_recent_event_keeps_old_project_in_scope(conn, make_repo) -> None:
    """An old first_seen_at does not drop a project out of scope once it has a recent
    event — the window tracks recent activity, not recent discovery."""
    repo = make_repo("r")
    p = project_for(conn, repo)
    stale = store.now_ms() - gitwatch.ACTIVE_WINDOW_MS - 1
    with conn:
        conn.execute("UPDATE projects SET first_seen_at = ? WHERE id = ?", (stale, p.id))
        conn.execute("INSERT INTO project_events (project_id, ts, kind, summary) "
                     "VALUES (?, ?, 'dirty', '0')", (p.id, store.now_ms() - 1000))
    assert gitwatch.GitWatcher(conn, since_ms=0).poll(now=store.now_ms()) > 0
    assert events(conn, "commit")
