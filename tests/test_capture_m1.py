"""M1 capture: user message text and length, agent output length only (验收 A4)."""
from __future__ import annotations

import io
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from attn import hook, paths, resolver, text
from attn.collectors import claude_hooks, codex
from attn.ingest import Ingest

AI_TEXT = "AI-OUTPUT-MUST-NOT-BE-STORED-" * 10
INJECTED = "INJECTED-CONTEXT-MUST-NOT-BE-STORED"
MIN = 60_000


# ---------------------------------------------------------------- helpers

class _Stdin:
    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)


def run_hook(monkeypatch, payload: dict) -> None:
    monkeypatch.setattr("sys.stdin", _Stdin(json.dumps(payload, ensure_ascii=False).encode("utf-8")))
    hook.main([])


def inbox() -> list[dict]:
    p = paths.claude_inbox()
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def write_lines(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def messages(conn: sqlite3.Connection, sid: str) -> list[tuple]:
    return [tuple(r) for r in conn.execute(
        "SELECT ts, text, chars FROM user_messages WHERE session_id = ? ORDER BY ts", (sid,))]


def outputs(conn: sqlite3.Connection, sid: str) -> list[int | None]:
    return [r[0] for r in conn.execute(
        "SELECT output_chars FROM agent_turns WHERE session_id = ? ORDER BY started_at", (sid,))]


def db_dump(conn: sqlite3.Connection) -> str:
    return "\n".join(conn.iterdump())


@pytest.fixture(autouse=True)
def _no_git(monkeypatch) -> None:
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)


# ---------------------------------------------------------------- counting

@pytest.mark.parametrize("value, expected", [
    ("继续", 2), ("  好 \n", 1), ("ok", 2), ("", 0), ("   ", 0), ("a b", 3), ("写一段测试", 5),
])
def test_count_chars(value: str, expected: int) -> None:
    assert text.count_chars(value) == expected


# ---------------------------------------------------------------- hook

def test_hook_keeps_prompt_and_its_length(monkeypatch) -> None:
    run_hook(monkeypatch, {"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                           "prompt_id": "p1", "prompt": " 继续 "})
    [line] = inbox()
    assert line["prompt"] == " 继续 " and line["prompt_chars"] == 2


def test_hook_stop_records_output_length_not_text(monkeypatch) -> None:
    run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "s1",
                           "last_assistant_message": AI_TEXT})
    [line] = inbox()
    assert line["output_chars"] == len(AI_TEXT)
    assert "AI-OUTPUT" not in paths.claude_inbox().read_text(encoding="utf-8")


def test_hook_prompt_only_on_user_prompt_submit(monkeypatch) -> None:
    run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "s1", "prompt": AI_TEXT})
    [line] = inbox()
    assert "prompt" not in line and "prompt_chars" not in line


def test_hook_caps_stored_prompt_but_counts_all(monkeypatch) -> None:
    long = "字" * (hook.MAX_PROMPT_CHARS + 500)
    run_hook(monkeypatch, {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": long})
    [line] = inbox()
    assert len(line["prompt"]) == hook.MAX_PROMPT_CHARS
    assert line["prompt_chars"] == len(long)


# ---------------------------------------------------------------- claude inbox -> db

class TestClaudeInbox:
    def collect(self, conn: sqlite3.Connection) -> int:
        return claude_hooks.ClaudeHookCollector(conn, Ingest(conn)).poll()

    def test_prompt_text_and_output_length(self, conn: sqlite3.Connection) -> None:
        write_lines(paths.claude_inbox(), [
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt_id": "p1", "ts": 1000,
             "prompt": "写个测试", "prompt_chars": 4},
            {"hook_event_name": "Stop", "session_id": "s1", "prompt_id": "p1", "ts": 9000,
             "output_chars": 1200},
        ])
        self.collect(conn)
        assert messages(conn, "s1") == [(1000, "写个测试", 4)]
        assert outputs(conn, "s1") == [1200]

    def test_chars_recomputed_when_missing(self, conn: sqlite3.Connection) -> None:
        write_lines(paths.claude_inbox(), [
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "ts": 1000, "prompt": " 好 "}])
        self.collect(conn)
        assert messages(conn, "s1") == [(1000, " 好 ", 1)]

    def test_old_inbox_line_without_prompt_still_makes_turn(self, conn: sqlite3.Connection) -> None:
        write_lines(paths.claude_inbox(), [
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "ts": 1000}])
        self.collect(conn)
        assert messages(conn, "s1") == []
        assert outputs(conn, "s1") == [None]

    def test_same_message_read_twice_is_stored_once(self, conn: sqlite3.Connection) -> None:
        line = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "ts": 1000, "prompt": "a"}
        ing = Ingest(conn)
        ing.user_message("claude", "s1", 1000, "a", 1)
        write_lines(paths.claude_inbox(), [line])
        self.collect(conn)
        assert len(messages(conn, "s1")) == 1


# ---------------------------------------------------------------- codex

def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def meta(sid: str = "c1") -> dict:
    return {"type": "session_meta", "timestamp": iso(500),
            "payload": {"id": sid, "cwd": "D:\\x", "thread_source": "user",
                        "base_instructions": {"text": INJECTED}}}


def started(ms: int, turn: str, trigger: str = "composer") -> dict:
    return {"type": "event_msg", "timestamp": iso(ms),
            "payload": {"type": "task_started", "turn_id": turn, "started_at": ms // 1000,
                        "turn_attribution": {"turn_trigger": trigger}}}


def user_item(ms: int, turn: str, body: str) -> dict:
    return {"type": "event_msg", "timestamp": iso(ms),
            "payload": {"type": "item_completed", "turn_id": turn, "started_at_ms": ms, "completed_at_ms": ms,
                        "item": {"type": "UserMessage", "id": "u-" + turn,
                                 "content": [{"type": "text", "text": body, "text_elements": []}]}}}


def agent_item(ms: int, turn: str, body: str, phase: str = "final_answer") -> dict:
    return {"type": "event_msg", "timestamp": iso(ms),
            "payload": {"type": "item_completed", "turn_id": turn, "started_at_ms": ms, "completed_at_ms": ms,
                        "item": {"type": "AgentMessage", "id": f"a-{turn}-{ms}", "phase": phase,
                                 "content": [{"type": "Text", "text": body}]}}}


def completed(ms: int, turn: str, last: str | None = AI_TEXT) -> dict:
    return {"type": "event_msg", "timestamp": iso(ms),
            "payload": {"type": "task_complete", "turn_id": turn, "completed_at": ms // 1000,
                        "last_agent_message": last}}


def response_user(turn: str) -> dict:
    return {"type": "response_item",
            "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": INJECTED}],
                         "internal_chat_message_metadata_passthrough": {"turn_id": turn}}}


class TestCodexMessages:
    def rollout(self, tmp_path: Path) -> Path:
        return tmp_path / "codex" / "sessions" / "2026" / "12" / "15" / "rollout-x-c1.jsonl"

    def poll(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        codex.CodexCollector(conn, Ingest(conn), codex_dir=tmp_path / "codex", backfill=True).poll()

    def test_user_text_and_final_answer_length(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        write_lines(self.rollout(tmp_path), [
            meta(), started(10_000, "t1"), response_user("t1"), user_item(10_100, "t1", "修一下 bug"),
            agent_item(20_000, "t1", "x" * 50, phase="commentary"),
            agent_item(30_000, "t1", "y" * 700), agent_item(31_000, "t1", "z" * 300),
            completed(32_000, "t1"),
        ])
        self.poll(conn, tmp_path)
        assert messages(conn, "c1") == [(10_100, "修一下 bug", 7)]
        assert outputs(conn, "c1") == [1000]

    def test_fallback_to_last_agent_message_length(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        write_lines(self.rollout(tmp_path), [
            meta(), started(10_000, "t1"), user_item(10_100, "t1", "好"), completed(20_000, "t1"),
        ])
        self.poll(conn, tmp_path)
        assert outputs(conn, "c1") == [len(AI_TEXT)]

    def test_no_output_at_all_stays_null(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        write_lines(self.rollout(tmp_path), [
            meta(), started(10_000, "t1"), user_item(10_100, "t1", "好"), completed(20_000, "t1", last=None),
        ])
        self.poll(conn, tmp_path)
        assert outputs(conn, "c1") == [None]

    def test_incremental_output_accumulates(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        path = self.rollout(tmp_path)
        write_lines(path, [meta(), started(10_000, "t1"), user_item(10_100, "t1", "a"),
                           agent_item(20_000, "t1", "y" * 10)])
        col = codex.CodexCollector(conn, Ingest(conn), codex_dir=tmp_path / "codex", backfill=True)
        col.poll()
        write_lines(path, [agent_item(21_000, "t1", "y" * 5), completed(22_000, "t1")])
        col.poll()
        assert outputs(conn, "c1") == [15]

    def test_no_ai_text_or_injected_context_stored(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        write_lines(self.rollout(tmp_path), [
            meta(), started(10_000, "t1"), response_user("t1"), user_item(10_100, "t1", "hello"),
            agent_item(20_000, "t1", AI_TEXT), completed(21_000, "t1"),
        ])
        self.poll(conn, tmp_path)
        dump = db_dump(conn)
        assert "AI-OUTPUT" not in dump and INJECTED not in dump
        assert "hello" in dump

    def test_guardian_turn_messages_ignored(self, conn: sqlite3.Connection, tmp_path: Path) -> None:
        write_lines(self.rollout(tmp_path), [
            meta(), started(10_000, "t1", "guardian_review"), agent_item(20_000, "t1", "y" * 9),
            completed(21_000, "t1"),
        ])
        self.poll(conn, tmp_path)
        assert outputs(conn, "c1") == []
