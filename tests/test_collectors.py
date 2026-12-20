from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from attn import paths, resolver, store
from attn.collectors import base, claude_hooks, claude_transcripts, codex
from attn.ingest import Ingest

SECRET = "PRIVATE-CONVERSATION-TEXT-42"
MIN = 60_000


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def write_lines(path: Path, records: list[dict], mode: str = "a") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode, encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


def turns(conn, sid: str) -> list[tuple]:
    rows = conn.execute("select started_at, ended_at, end_reason from agent_turns "
                        "where session_id=? order by started_at", (sid,))
    return [tuple(r) for r in rows]


@pytest.fixture
def work(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
    d = tmp_path / "proj"
    d.mkdir()
    return d


# ---------------------------------------------------------------- base reader

class TestLineReader:
    def test_reads_only_new_complete_lines(self, conn, tmp_path: Path):
        f = tmp_path / "a.jsonl"
        f.write_text('{"a":1}\n{"b":2}\n{"c":', encoding="utf-8")
        reader = base.LineReader(conn, "test")
        assert [x for x in reader.read(f)] == ['{"a":1}', '{"b":2}']
        assert list(reader.read(f)) == []
        with open(f, "a", encoding="utf-8") as fh:
            fh.write('3}\n')
        assert list(reader.read(f)) == ['{"c":3}']

    def test_offset_survives_new_reader(self, conn, tmp_path: Path):
        f = tmp_path / "a.jsonl"
        f.write_text('{"a":1}\n', encoding="utf-8")
        list(base.LineReader(conn, "test").read(f))
        assert list(base.LineReader(conn, "test").read(f)) == []

    def test_truncated_file_restarts(self, conn, tmp_path: Path):
        f = tmp_path / "a.jsonl"
        f.write_text('{"a":1}\n{"b":2}\n', encoding="utf-8")
        reader = base.LineReader(conn, "test")
        list(reader.read(f))
        f.write_text('{"z":9}\n', encoding="utf-8")
        assert list(reader.read(f)) == ['{"z":9}']

    def test_missing_file(self, conn, tmp_path: Path):
        assert list(base.LineReader(conn, "test").read(tmp_path / "nope")) == []

    def test_prefilter_skips_lines_without_marker(self, conn, tmp_path: Path):
        f = tmp_path / "a.jsonl"
        f.write_text('{"type":"x"}\n{"type":"keep"}\n', encoding="utf-8")
        got = list(base.LineReader(conn, "test").read(f, markers=('"keep"',)))
        assert got == ['{"type":"keep"}']

    def test_invalid_utf8_does_not_crash(self, conn, tmp_path: Path):
        f = tmp_path / "a.jsonl"
        f.write_bytes(b'{"a":"\xff"}\n')
        assert len(list(base.LineReader(conn, "test").read(f))) == 1

    def test_replaced_file_same_size_restarts(self, conn, tmp_path: Path):
        f = tmp_path / "a.jsonl"
        f.write_text('{"a":1}\n', encoding="utf-8")
        reader = base.LineReader(conn, "test")
        list(reader.read(f))
        f.unlink()
        f.write_text('{"b":2}\n{"c":3}\n', encoding="utf-8")
        assert list(reader.read(f)) == ['{"b":2}', '{"c":3}']

    def test_overlong_line_is_skipped_not_stuck(self, conn, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(base, "MAX_LINE_BYTES", 16)
        f = tmp_path / "a.jsonl"
        f.write_text('{"x":"' + "y" * 40 + '"}\n{"ok":1}\n', encoding="utf-8")
        assert list(base.LineReader(conn, "test").read(f)) == ['{"ok":1}']

    def test_crlf_lines(self, conn, tmp_path: Path):
        f = tmp_path / "a.jsonl"
        f.write_bytes(b'{"a":1}\r\n{"b":2}\r\n')
        assert list(base.LineReader(conn, "test").read(f)) == ['{"a":1}', '{"b":2}']

    def test_start_at_end_for_new_files(self, conn, tmp_path: Path):
        f = tmp_path / "old.jsonl"
        f.write_text('{"a":1}\n', encoding="utf-8")
        reader = base.LineReader(conn, "test")
        reader.skip_to_end(f)
        assert list(reader.read(f)) == []


# ---------------------------------------------------------------- claude hooks

class TestClaudeHooks:
    def collect(self, conn) -> int:
        return claude_hooks.ClaudeHookCollector(conn, Ingest(conn)).poll()

    def test_prompt_and_stop_make_a_turn(self, conn, work):
        write_lines(paths.claude_inbox(), [
            {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": str(work), "ts": 1000, "source": "startup"},
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": str(work), "prompt_id": "p1", "ts": 2000},
            {"hook_event_name": "Stop", "session_id": "s1", "prompt_id": "p1", "ts": 2000 + 5 * MIN},
        ])
        assert self.collect(conn) == 3
        assert turns(conn, "s1") == [(2000, 2000 + 5 * MIN, "complete")]
        row = conn.execute("select tool, project_id from sessions where id='s1'").fetchone()
        assert row["tool"] == "claude" and row["project_id"] is not None

    def test_session_end_interrupts(self, conn):
        write_lines(paths.claude_inbox(), [
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "ts": 1000},
            {"hook_event_name": "SessionEnd", "session_id": "s1", "ts": 9000, "reason": "prompt_input_exit"},
        ])
        self.collect(conn)
        assert turns(conn, "s1") == [(1000, 9000, "interrupted")]

    def test_notification_only_touches_session(self, conn):
        write_lines(paths.claude_inbox(), [
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "ts": 1000},
            {"hook_event_name": "Notification", "session_id": "s1", "ts": 3000, "notification_type": "permission_prompt"},
        ])
        self.collect(conn)
        assert turns(conn, "s1") == [(1000, None, None)]
        assert conn.execute("select last_seen_at from sessions").fetchone()[0] == 3000

    def test_bad_lines_skipped(self, conn):
        p = paths.claude_inbox()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('garbage\n{"hook_event_name":"Stop"}\n{"session_id":"s"}\n', encoding="utf-8")
        assert self.collect(conn) == 0

    def test_incremental(self, conn):
        write_lines(paths.claude_inbox(), [{"hook_event_name": "UserPromptSubmit", "session_id": "s1", "ts": 1000}])
        self.collect(conn)
        write_lines(paths.claude_inbox(), [{"hook_event_name": "Stop", "session_id": "s1", "ts": 4000}])
        assert self.collect(conn) == 1
        assert turns(conn, "s1") == [(1000, 4000, "complete")]


# ---------------------------------------------------------------- claude transcripts

def human(ms: int, **extra) -> dict:
    return {"type": "user", "timestamp": iso(ms), "sessionId": "s1", "cwd": "X",
            "origin": {"kind": "human"}, "promptSource": "typed", "promptId": f"p{ms}",
            "message": {"role": "user", "content": SECRET}, **extra}


class TestClaudeTranscripts:
    def project_dir(self, tmp_path: Path) -> Path:
        return tmp_path / "claude_projects"

    def collector(self, conn, tmp_path: Path) -> claude_transcripts.ClaudeTranscriptCollector:
        return claude_transcripts.ClaudeTranscriptCollector(
            conn, Ingest(conn), projects_dir=self.project_dir(tmp_path), backfill=True)

    def transcript(self, tmp_path: Path, sid: str = "s1") -> Path:
        return self.project_dir(tmp_path) / "D--proj" / f"{sid}.jsonl"

    def test_title_last_wins_and_text_not_stored(self, conn, tmp_path: Path):
        f = self.transcript(tmp_path)
        write_lines(f, [
            {"type": "ai-title", "aiTitle": "First title", "sessionId": "s1"},
            {"type": "assistant", "timestamp": iso(1500), "message": {"content": SECRET}},
            {"type": "ai-title", "aiTitle": "Better title", "sessionId": "s1"},
        ])
        self.collector(conn, tmp_path).poll()
        assert conn.execute("select title from sessions where id='s1'").fetchone()[0] == "Better title"
        dump = "\n".join(str(tuple(r)) for t in ("sessions", "agent_turns")
                         for r in conn.execute(f"select * from {t}"))
        assert SECRET not in dump

    def test_human_prompt_and_turn_duration(self, conn, tmp_path: Path):
        f = self.transcript(tmp_path)
        write_lines(f, [
            human(1000),
            {"type": "user", "timestamp": iso(2000), "sessionId": "s1", "toolUseResult": {}, "message": {"content": SECRET}},
            {"type": "user", "timestamp": iso(2500), "sessionId": "s1", "origin": {"kind": "task-notification"}, "promptSource": "system"},
            {"type": "system", "subtype": "turn_duration", "timestamp": iso(1000 + 3 * MIN), "sessionId": "s1", "durationMs": 3 * MIN},
        ])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "s1") == [(1000, 1000 + 3 * MIN, "complete")]

    def test_queued_prompt_does_not_split_turn(self, conn, tmp_path: Path):
        f = self.transcript(tmp_path)
        q = human(1000 + MIN)
        q["promptSource"] = "queued"
        write_lines(f, [human(1000), q,
                        {"type": "system", "subtype": "turn_duration", "timestamp": iso(1000 + 2 * MIN), "sessionId": "s1"}])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "s1") == [(1000, 1000 + 2 * MIN, "complete")]

    def test_interrupt_marker_closes_turn(self, conn, tmp_path: Path):
        f = self.transcript(tmp_path)
        write_lines(f, [
            human(1000),
            {"type": "user", "timestamp": iso(1000 + 2 * MIN), "sessionId": "s1",
             "interruptedMessageId": "m1", "promptId": "x", "message": {"content": SECRET}},
        ])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "s1") == [(1000, 1000 + 2 * MIN, "interrupted")]

    def test_legacy_plain_text_user_record_is_prompt(self, conn, tmp_path: Path):
        f = self.transcript(tmp_path)
        write_lines(f, [{"type": "user", "timestamp": iso(1000), "sessionId": "s1", "promptId": "p",
                         "message": {"role": "user", "content": SECRET}}])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "s1") == [(1000, None, None)]

    def test_sidechain_and_meta_ignored(self, conn, tmp_path: Path):
        f = self.transcript(tmp_path)
        write_lines(f, [human(1000, isSidechain=True), human(2000, isMeta=True)])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "s1") == []

    def test_subagent_files_ignored(self, conn, tmp_path: Path):
        f = self.project_dir(tmp_path) / "D--proj" / "s1" / "subagents" / "agent-1.jsonl"
        write_lines(f, [human(1000)])
        self.collector(conn, tmp_path).poll()
        assert conn.execute("select count(*) from sessions").fetchone()[0] == 0

    def test_hook_and_transcript_report_same_prompt_once(self, conn, tmp_path: Path):
        write_lines(paths.claude_inbox(), [
            {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt_id": "p1000", "ts": 1280}])
        claude_hooks.ClaudeHookCollector(conn, Ingest(conn)).poll()
        write_lines(self.transcript(tmp_path), [human(1000)])
        self.collector(conn, tmp_path).poll()
        assert len(turns(conn, "s1")) == 1

    def test_new_transcript_after_start_is_read_from_beginning(self, conn, tmp_path: Path):
        c = claude_transcripts.ClaudeTranscriptCollector(
            conn, Ingest(conn), projects_dir=self.project_dir(tmp_path), backfill=False,
            history_cutoff=time.time() - 60)
        c.poll()
        write_lines(self.transcript(tmp_path, "s9"), [human(5000, sessionId="s9")])
        c.poll()
        assert turns(conn, "s9") == [(5000, None, None)]

    def test_no_backfill_starts_at_end(self, conn, tmp_path: Path):
        write_lines(self.transcript(tmp_path), [human(1000)])
        c = claude_transcripts.ClaudeTranscriptCollector(
            conn, Ingest(conn), projects_dir=self.project_dir(tmp_path), backfill=False,
            history_cutoff=time.time() + 60)
        c.poll()
        assert turns(conn, "s1") == []
        write_lines(self.transcript(tmp_path), [human(5000)])
        c.poll()
        assert turns(conn, "s1") == [(5000, None, None)]

    def test_title_seen_before_backfill_cutoff_is_kept(self, conn, tmp_path: Path):
        """开工前已有的会话：不回放旧消息，但标题要拿到（前台匹配需要）。"""
        write_lines(self.transcript(tmp_path), [human(1000), {"type": "ai-title", "aiTitle": "T", "sessionId": "s1"}])
        claude_transcripts.ClaudeTranscriptCollector(
            conn, Ingest(conn), projects_dir=self.project_dir(tmp_path), backfill=False,
            history_cutoff=time.time() + 60).poll()
        assert conn.execute("select title from sessions where id='s1'").fetchone()[0] == "T"
        assert turns(conn, "s1") == []


# ---------------------------------------------------------------- codex

def meta(cwd: str, source: str = "user", sid: str = "c1") -> dict:
    return {"type": "session_meta", "timestamp": iso(500),
            "payload": {"id": sid, "cwd": cwd, "thread_source": source, "originator": "Codex Desktop",
                        "base_instructions": {"text": SECRET}}}


def started(ms: int, turn: str, trigger: str = "composer") -> dict:
    return {"type": "event_msg", "timestamp": iso(ms + 300),
            "payload": {"type": "task_started", "turn_id": turn, "started_at": ms // 1000,
                        "turn_attribution": {"turn_trigger": trigger}}}


def completed(ms: int, turn: str, kind: str = "task_complete") -> dict:
    return {"type": "event_msg", "timestamp": iso(ms + 300),
            "payload": {"type": kind, "turn_id": turn, "completed_at": ms // 1000,
                        "last_agent_message": SECRET, "reason": "interrupted"}}


class TestCodex:
    def sessions_dir(self, tmp_path: Path) -> Path:
        return tmp_path / "codex" / "sessions"

    def rollout(self, tmp_path: Path, name: str = "rollout-2026-12-14T10-00-00-c1.jsonl") -> Path:
        return self.sessions_dir(tmp_path) / "2026" / "12" / "14" / name

    def collector(self, conn, tmp_path: Path, backfill: bool = True,
                  cutoff: float | None = None) -> codex.CodexCollector:
        return codex.CodexCollector(conn, Ingest(conn), codex_dir=tmp_path / "codex", backfill=backfill,
                                    history_cutoff=cutoff)

    def test_user_turns(self, conn, tmp_path: Path, work):
        write_lines(self.rollout(tmp_path), [
            meta("\\\\?\\" + str(work)),
            started(10_000, "t1"), completed(10_000 + 2 * MIN, "t1"),
            started(10_000 + 5 * MIN, "t2"), completed(10_000 + 6 * MIN, "t2", "turn_aborted"),
        ])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "c1") == [(10_000, 10_000 + 2 * MIN, "complete"),
                                     (10_000 + 5 * MIN, 10_000 + 6 * MIN, "interrupted")]
        row = conn.execute("select tool, project_id from sessions where id='c1'").fetchone()
        assert row["tool"] == "codex" and store.get_project(conn, row["project_id"]).name == "proj"

    def test_non_user_triggers_ignored(self, conn, tmp_path: Path):
        write_lines(self.rollout(tmp_path), [
            meta("D:\\x"), started(10_000, "t1", "guardian_review"), completed(20_000, "t1"),
            started(30_000, "t2", "automation_heartbeat_scheduled"),
        ])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "c1") == []

    def test_resume_and_edit_count_as_user(self, conn, tmp_path: Path):
        write_lines(self.rollout(tmp_path), [
            meta("D:\\x"), started(10_000, "t1", "edit_user_message"), started(20_000 + MIN, "t2", "resume_interrupted_task"),
        ])
        self.collector(conn, tmp_path).poll()
        assert len(turns(conn, "c1")) == 2

    def test_subagent_and_guardian_threads_ignored(self, conn, tmp_path: Path):
        write_lines(self.rollout(tmp_path), [meta("D:\\x", source="subagent"), started(10_000, "t1")])
        write_lines(self.rollout(tmp_path, "rollout-b.jsonl"),
                    [meta("D:\\y", source="guardian_review", sid="g1"), started(10_000, "t1")])
        self.collector(conn, tmp_path).poll()
        assert conn.execute("select count(*) from sessions").fetchone()[0] == 0

    def test_dict_source_subagent_ignored(self, conn, tmp_path: Path):
        m = meta("D:\\x")
        m["payload"].pop("thread_source")
        m["payload"]["source"] = {"subagent": {"other": 1}}
        write_lines(self.rollout(tmp_path), [m, started(10_000, "t1")])
        self.collector(conn, tmp_path).poll()
        assert conn.execute("select count(*) from sessions").fetchone()[0] == 0

    def test_old_rollout_without_started_at_uses_record_time(self, conn, tmp_path: Path):
        s = started(10_000, "t1")
        del s["payload"]["started_at"]
        write_lines(self.rollout(tmp_path), [meta("D:\\x"), s])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "c1") == [(10_300, None, None)]

    def test_incremental_append_uses_remembered_meta(self, conn, tmp_path: Path):
        f = self.rollout(tmp_path)
        write_lines(f, [meta("D:\\x"), started(10_000, "t1")])
        c = self.collector(conn, tmp_path)
        c.poll()
        write_lines(f, [completed(70_000, "t1")])
        self.collector(conn, tmp_path).poll()  # new collector instance, same db
        assert turns(conn, "c1") == [(10_000, 70_000, "complete")]

    def test_titles_from_state_db(self, conn, tmp_path: Path, monkeypatch):
        write_lines(self.rollout(tmp_path), [meta("D:\\x"), started(10_000, "t1")])
        monkeypatch.setattr(codex, "read_thread_titles", lambda codex_dir: {"c1": "Codex title"})
        self.collector(conn, tmp_path).poll(titles=True)
        assert conn.execute("select title from sessions where id='c1'").fetchone()[0] == "Codex title"

    def test_read_thread_titles_only_metadata(self, tmp_path: Path):
        d = tmp_path / "codex"
        d.mkdir()
        db = sqlite3.connect(d / "state_5.sqlite")
        db.execute("create table threads (id text, title text, name text, first_user_message text, preview text)")
        db.execute("insert into threads values ('a', 'T-a', NULL, ?, ?)", (SECRET, SECRET))
        db.execute("insert into threads values ('b', NULL, 'N-b', ?, ?)", (SECRET, SECRET))
        db.execute("insert into threads values ('c', ?, '整理 PPT 附图', ?, ?)",
                   ("\\\n&#x20; ▎ 请参照附图", SECRET, SECRET))
        db.execute("insert into threads values ('d', '备用标题', '   ', ?, ?)", (SECRET, SECRET))
        db.execute("insert into threads values ('e', '&#x20; ▎ 请参照附图', NULL, ?, ?)", (SECRET, SECRET))
        db.execute("insert into threads values ('f', ?, NULL, ?, ?)", ("长消息" * 60, SECRET, SECRET))
        db.commit()
        db.close()
        assert codex.read_thread_titles(d) == {
            "a": "T-a", "b": "N-b", "c": "整理 PPT 附图", "d": "备用标题", "e": None, "f": None,
        }

    @pytest.mark.parametrize("column", ["name", "title"])
    def test_single_title_column(self, tmp_path: Path, column: str):
        with sqlite3.connect(tmp_path / "state_5.sqlite") as db:
            db.execute(f"create table threads (id text, {column} text)")
            db.execute("insert into threads values ('a', '演示文稿')")
        db.close()
        assert codex.read_thread_titles(tmp_path) == {"a": "演示文稿"}

    def test_sidebar_rename_replaces_prompt_without_new_turn(self, conn, tmp_path: Path, work):
        from attn.rules.engine import Engine

        write_lines(self.rollout(tmp_path), [meta(str(work)), started(10_000, "t1")])
        d = tmp_path / "codex"
        raw = "\\\n&#x20; ▎ 请参照附图"
        with sqlite3.connect(d / "state_5.sqlite") as db:
            db.execute("create table threads (id text, name text, title text)")
            db.execute("insert into threads values ('c1', NULL, ?)", (raw,))
            db.execute("insert into threads values ('c2', '另一条对话', ?)", (raw,))
        collector = self.collector(conn, tmp_path)
        collector.poll()
        conn.execute("update sessions set title=? where id='c1'", (raw,))
        conn.commit()
        collector.refresh_titles()
        engine = Engine(conn)
        assert engine.tick(11_000)["lines"][0]["label"] == "proj · c1"
        for name in ("处理 PPT 附图", "整理 PPT 附图并逐页核对最后一版演示文稿"):
            with db:
                db.execute("update threads set name=? where id='c1'", (name,))
            write_lines(d / "session_index.jsonl", [{"id": "c1", "thread_name": name}])
            collector.poll()
            line, = engine.tick(12_000)["lines"]
            assert (line["session_id"], line["label"]) == ("c1", name)
        db.close()
        assert collector.refresh_titles() == 0
        (d / "state_5.sqlite").unlink()
        assert collector.refresh_titles() == 0
        assert engine.tick(13_000)["lines"][0]["label"] == name
        assert turns(conn, "c1") == [(10_000, None, None)]

    def test_no_backfill_skips_existing_files_but_reads_meta(self, conn, tmp_path: Path):
        f = self.rollout(tmp_path)
        write_lines(f, [meta("D:\\x"), started(10_000, "t1")])
        c = self.collector(conn, tmp_path, backfill=False, cutoff=time.time() + 60)
        c.poll()
        assert turns(conn, "c1") == []
        write_lines(f, [started(10_000 + 2 * MIN, "t2")])
        c.poll()
        assert turns(conn, "c1") == [(10_000 + 2 * MIN, None, None)]

    def test_file_created_after_start_is_read_from_beginning(self, conn, tmp_path: Path):
        """attnd 运行期间新建的 rollout：第一轮不能丢。"""
        c = self.collector(conn, tmp_path, backfill=False, cutoff=time.time() - 60)
        c.poll()  # startup: nothing yet
        write_lines(self.rollout(tmp_path), [meta("D:\\x"), started(10_000, "t1")])
        c.poll()
        assert turns(conn, "c1") == [(10_000, None, None)]

    def test_meta_not_ready_is_retried(self, conn, tmp_path: Path):
        """第一行还没写完：不缓存失败、不推进 offset，下次轮询再读。"""
        f = self.rollout(tmp_path)
        f.parent.mkdir(parents=True, exist_ok=True)
        full = json.dumps(meta("D:\\x")) + "\n"
        f.write_text(full[:40], encoding="utf-8")  # partial first line
        c = self.collector(conn, tmp_path)
        c.poll()
        f.write_text(full + json.dumps(started(10_000, "t1")) + "\n", encoding="utf-8")
        c.poll()
        assert turns(conn, "c1") == [(10_000, None, None)]

    def test_meta_found_after_first_line(self, conn, tmp_path: Path):
        write_lines(self.rollout(tmp_path), [{"type": "world_state", "payload": {}}, meta("D:\\x"),
                                             started(10_000, "t1")])
        self.collector(conn, tmp_path).poll()
        assert turns(conn, "c1") == [(10_000, None, None)]

    def test_infinite_timestamp_does_not_crash(self, conn, tmp_path: Path):
        f = self.rollout(tmp_path)
        write_lines(f, [meta("D:\\x")])
        with open(f, "a", encoding="utf-8") as fh:
            fh.write('{"type":"event_msg","timestamp":"2026-12-14T00:00:00Z","payload":{"type":"task_started",'
                     '"turn_id":"t1","started_at":Infinity}}\n')
        self.collector(conn, tmp_path).poll()
        assert len(turns(conn, "c1")) == 1  # falls back to the record timestamp

    def test_large_first_line_and_secret_not_stored(self, conn, tmp_path: Path):
        m = meta("D:\\x")
        m["payload"]["base_instructions"] = {"text": SECRET * 2000}
        write_lines(self.rollout(tmp_path), [m, started(10_000, "t1")])
        self.collector(conn, tmp_path).poll()
        dump = "\n".join(str(tuple(r)) for t in ("sessions", "agent_turns", "collector_state")
                         for r in conn.execute(f"select * from {t}"))
        assert SECRET not in dump
