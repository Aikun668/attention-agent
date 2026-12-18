from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from attn import hook, paths

SECRET = "PRIVATE-CONVERSATION-TEXT-42"


class _Stdin:
    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)


def run_hook(monkeypatch, payload: object, raw: str | None = None, data: bytes | None = None) -> int:
    if data is None:
        text = raw if raw is not None else json.dumps(payload, ensure_ascii=False)
        data = text.encode("utf-8")
    monkeypatch.setattr("sys.stdin", _Stdin(data))
    return hook.main([])


def inbox_lines() -> list[dict]:
    p = paths.claude_inbox()
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_whitelist_only(monkeypatch):
    payload = {
        "hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "D:\\p",
        "transcript_path": "C:\\t.jsonl", "prompt_id": "p1", "permission_mode": "auto",
        "prompt": SECRET, "last_assistant_message": SECRET, "message": SECRET,
        "tool_input": {"command": SECRET},
    }
    assert run_hook(monkeypatch, payload) == 0
    [line] = inbox_lines()
    assert set(line) <= hook.KEEP | {"ts", "prompt", "prompt_chars"}
    assert line["hook_event_name"] == "UserPromptSubmit" and line["prompt_id"] == "p1"
    # the user's own prompt is kept (M1); AI output, notification text and tool input are not
    assert line["prompt"] == SECRET
    assert paths.claude_inbox().read_text(encoding="utf-8").count(SECRET) == 1


def test_adds_local_timestamp(monkeypatch):
    run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "s1"})
    [line] = inbox_lines()
    assert isinstance(line["ts"], int) and line["ts"] > 1_700_000_000_000


def test_notification_type_kept_but_message_dropped(monkeypatch):
    run_hook(monkeypatch, {"hook_event_name": "Notification", "session_id": "s1",
                           "notification_type": "permission_prompt", "message": SECRET})
    [line] = inbox_lines()
    assert line["notification_type"] == "permission_prompt" and "message" not in line


def test_long_values_truncated(monkeypatch):
    run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "x" * 5000})
    [line] = inbox_lines()
    assert len(line["session_id"]) <= hook.MAX_VALUE_LEN


def test_non_string_values_dropped(monkeypatch):
    run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "s1", "cwd": {"a": SECRET}})
    [line] = inbox_lines()
    assert "cwd" not in line


@pytest.mark.parametrize("raw", ["", "not json", "[1,2]", "null"])
def test_bad_input_exits_zero_and_writes_nothing(monkeypatch, raw: str):
    assert run_hook(monkeypatch, None, raw=raw) == 0
    assert inbox_lines() == []


def test_missing_event_name_ignored(monkeypatch):
    assert run_hook(monkeypatch, {"session_id": "s1"}) == 0
    assert inbox_lines() == []


def test_paused_writes_nothing(monkeypatch):
    paths.paused_flag().parent.mkdir(parents=True, exist_ok=True)
    paths.paused_flag().touch()
    assert run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "s1"}) == 0
    assert inbox_lines() == []


def test_write_failure_still_exits_zero(monkeypatch):
    def boom(*a, **kw):
        raise PermissionError("locked")

    monkeypatch.setattr(hook, "_append", boom)
    assert run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "s1"}) == 0


def test_appends_multiple(monkeypatch):
    run_hook(monkeypatch, {"hook_event_name": "SessionStart", "session_id": "s1"})
    run_hook(monkeypatch, {"hook_event_name": "Stop", "session_id": "s1"})
    assert [x["hook_event_name"] for x in inbox_lines()] == ["SessionStart", "Stop"]


def test_entry_point_never_raises(monkeypatch):
    monkeypatch.setattr(hook, "main", lambda argv=None: 1 / 0)
    with pytest.raises(SystemExit) as exc:
        hook.entry()
    assert exc.value.code == 0


def test_utf8_stdin_regardless_of_locale(monkeypatch):
    """中文 Windows 默认 cp936：stdin 必须按 UTF-8 解码，否则中文路径会乱码或整条丢失。"""
    cwd = "C:\\Users\\测试用户\\项目"
    payload = {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": cwd}
    assert run_hook(monkeypatch, None, data=json.dumps(payload, ensure_ascii=False).encode("utf-8")) == 0
    [line] = inbox_lines()
    assert line["cwd"] == cwd


def test_huge_prompt_still_records_event(monkeypatch):
    """超长粘贴：照样记下事件；正文截到上限，字数按全文算。"""
    big = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "D:\\p",
                      "prompt_id": "p9", "prompt": SECRET * 300_000}).encode("utf-8")
    assert len(big) > 4 * 1024 * 1024  # larger than the old read cap
    assert run_hook(monkeypatch, None, data=big) == 0
    [line] = inbox_lines()
    assert line["hook_event_name"] == "UserPromptSubmit" and line["prompt_id"] == "p9"
    assert len(line["prompt"]) == hook.MAX_PROMPT_CHARS
    assert line["prompt_chars"] == len((SECRET * 300_000).strip())
