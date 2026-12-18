from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from attn import collect, paths, resolver
from tests.test_collectors import SECRET, completed, human, iso, meta, started, write_lines

MIN = 60_000


def setup_sources(tmp_path: Path, work: Path) -> tuple[Path, Path]:
    claude_dir = tmp_path / "claude_projects"
    codex_dir = tmp_path / "codex"
    write_lines(paths.claude_inbox(), [
        {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": str(work), "ts": 1000,
         "prompt_id": "p1000"},
        {"hook_event_name": "Stop", "session_id": "s1", "ts": 1000 + 5 * MIN},
    ])
    write_lines(claude_dir / "D--proj" / "s1.jsonl", [
        human(1000), {"type": "ai-title", "aiTitle": "Title one", "sessionId": "s1"},
        {"type": "assistant", "timestamp": iso(2000), "message": {"content": SECRET}},
    ])
    write_lines(codex_dir / "sessions" / "2026" / "12" / "14" / "rollout-x.jsonl", [
        meta(str(work)), started(2 * MIN, "t1"), completed(4 * MIN, "t1"),
    ])
    return claude_dir, codex_dir


def test_run_once_collects_all_sources(conn, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
    work = tmp_path / "proj"
    work.mkdir()
    claude_dir, codex_dir = setup_sources(tmp_path, work)
    cs = collect.CollectorSet(conn, backfill=True, claude_projects_dir=claude_dir, codex_dir=codex_dir)
    r = cs.run_once(now=10 * MIN)
    assert r.hooks == 2 and r.codex == 2 and r.transcripts >= 2
    sessions = {row["id"]: row for row in conn.execute("select * from sessions")}
    assert set(sessions) == {"s1", "c1"}
    assert sessions["s1"]["title"] == "Title one"
    assert sessions["s1"]["project_id"] == sessions["c1"]["project_id"]
    assert conn.execute("select count(*) from agent_turns where ended_at is not null").fetchone()[0] == 2


def test_d1_no_conversation_text_anywhere_in_db(tmp_path: Path, monkeypatch):
    """隐私红线：用户自己的消息可以存；AI 输出和注入的上下文不落地（数据库和收件箱都没有）。"""
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
    work = tmp_path / "proj"
    work.mkdir()
    claude_dir, codex_dir = setup_sources(tmp_path, work)
    db = tmp_path / "d1.db"
    from attn import hook
    import io
    user_text = "USER-OWN-MESSAGE-IS-KEPT"
    class _Stdin:
        buffer = io.BytesIO(json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s2",
                                        "prompt": user_text, "last_assistant_message": SECRET}).encode())

    monkeypatch.setattr("sys.stdin", _Stdin())
    hook.main([])
    from attn import store
    c = store.connect(db)
    collect.CollectorSet(c, backfill=True, claude_projects_dir=claude_dir, codex_dir=codex_dir).run_once()
    c.close()
    raw = sqlite3.connect(db)
    raw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    raw.close()
    data = db.read_bytes()
    assert SECRET.encode() not in data
    assert user_text.encode() in data
    assert SECRET not in paths.claude_inbox().read_text(encoding="utf-8")


def test_failing_source_does_not_stop_others(conn, tmp_path: Path, monkeypatch):
    cs = collect.CollectorSet(conn, claude_projects_dir=tmp_path / "x", codex_dir=tmp_path / "y")

    def boom():
        raise OSError("disk")

    monkeypatch.setattr(cs.hooks, "poll", boom)
    write_lines(tmp_path / "y" / "sessions" / "rollout-a.jsonl", [meta("D:\\x"), started(MIN, "t1")])
    cs = collect.CollectorSet(conn, backfill=True, claude_projects_dir=tmp_path / "x", codex_dir=tmp_path / "y")
    monkeypatch.setattr(cs.hooks, "poll", boom)
    r = cs.run_once()
    assert r.hooks == 0 and r.codex == 1


def test_expire_runs(conn, tmp_path: Path):
    cs = collect.CollectorSet(conn, claude_projects_dir=tmp_path / "x", codex_dir=tmp_path / "y")
    cs.ingest.prompt("claude", "s1", 0)
    assert cs.run_once(now=61 * MIN).expired == 1


def test_unexpected_error_in_source_is_contained(conn, tmp_path: Path, monkeypatch):
    cs = collect.CollectorSet(conn, claude_projects_dir=tmp_path / "x", codex_dir=tmp_path / "y")
    monkeypatch.setattr(cs.hooks, "poll", lambda: int(float("inf")))
    assert cs.run_once().hooks == 0
