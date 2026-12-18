from __future__ import annotations

from pathlib import Path

import pytest

from attn import ingest, resolver, store

MIN = 60_000


@pytest.fixture
def ing(conn) -> ingest.Ingest:
    return ingest.Ingest(conn)


@pytest.fixture
def work(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
    d = tmp_path / "proj"
    d.mkdir()
    return d


def turns(conn, sid: str) -> list[tuple]:
    rows = conn.execute("select started_at, ended_at, end_reason, ext_id from agent_turns "
                        "where session_id=? order by started_at", (sid,))
    return [tuple(r) for r in rows]


class TestSessions:
    def test_session_created_with_project(self, conn, ing, work):
        ing.touch("claude", "s1", 1000, cwd=str(work))
        row = conn.execute("select * from sessions where id='s1'").fetchone()
        assert row["tool"] == "claude" and row["started_at"] == 1000 and row["last_seen_at"] == 1000
        assert store.get_project(conn, row["project_id"]).name == "proj"

    def test_first_cwd_is_kept(self, conn, ing, work, tmp_path: Path):
        other = tmp_path / "other"
        other.mkdir()
        ing.touch("claude", "s1", 1000, cwd=str(work))
        ing.touch("claude", "s1", 2000, cwd=str(other))
        row = conn.execute("select cwd, last_seen_at from sessions where id='s1'").fetchone()
        assert row["cwd"] == str(work) and row["last_seen_at"] == 2000

    def test_cwd_filled_later(self, conn, ing, work):
        ing.touch("claude", "s1", 1000)
        assert conn.execute("select project_id from sessions").fetchone()[0] is None
        ing.touch("claude", "s1", 2000, cwd=str(work))
        assert conn.execute("select project_id from sessions").fetchone()[0] is not None

    def test_title_last_wins(self, conn, ing):
        ing.touch("claude", "s1", 1000, title="first")
        ing.touch("claude", "s1", 2000, title="second")
        ing.touch("claude", "s1", 3000)
        assert conn.execute("select title from sessions").fetchone()[0] == "second"

    def test_last_seen_never_goes_back(self, conn, ing):
        ing.touch("claude", "s1", 5000)
        ing.touch("claude", "s1", 3000)
        row = conn.execute("select started_at, last_seen_at from sessions").fetchone()
        assert tuple(row) == (3000, 5000)

    def test_a6_new_repo_session_creates_discovered_project(self, conn, ing, work):
        """验收 A6 数据部分：从未出现过的仓库开新会话 → 新项目 source=discovered，first_seen_at=现在。"""
        before = store.now_ms()
        ing.touch("codex", "c1", before, cwd=str(work))
        [p] = store.list_projects(conn)
        assert p.source == "discovered" and p.first_seen_at >= before

    def test_retry_unresolved_sessions(self, conn, ing, work, monkeypatch):
        def broken(path):
            raise resolver.GitError("down")

        monkeypatch.setattr(resolver, "git_repo_root", broken)
        ing.touch("claude", "s1", 1000, cwd=str(work))
        assert conn.execute("select project_id from sessions").fetchone()[0] is None
        resolver.clear_negative_cache()
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        assert ing.retry_unresolved() == 1
        assert conn.execute("select project_id from sessions").fetchone()[0] is not None


class TestTurns:
    def test_prompt_then_stop(self, conn, ing):
        ing.prompt("claude", "s1", 1000, ext_id="p1")
        ing.turn_end("claude", "s1", 5000, "complete", ext_id="p1")
        assert turns(conn, "s1") == [(1000, 5000, "complete", "p1")]

    def test_duplicate_prompt_by_ext_id(self, conn, ing):
        ing.prompt("claude", "s1", 1000, ext_id="p1")
        ing.prompt("claude", "s1", 1300, ext_id="p1")
        assert len(turns(conn, "s1")) == 1

    def test_duplicate_prompt_by_time_window(self, conn, ing):
        """hook 和 transcript 各报一次同一条消息，相差不到 5 秒。"""
        ing.prompt("claude", "s1", 1000, ext_id="p1")
        ing.prompt("claude", "s1", 1280)
        assert len(turns(conn, "s1")) == 1

    def test_different_ext_ids_are_not_merged_by_time(self, conn, ing):
        """Esc 后 3 秒内再发一条：两个 prompt_id 不同，不能按时间窗合并。"""
        ing.prompt("claude", "s1", 1000, ext_id="p1")
        ing.prompt("claude", "s1", 4000, ext_id="p2")
        assert [t[3] for t in turns(conn, "s1")] == ["p1", "p2"]

    def test_unknown_ext_id_end_with_several_open_turns_is_ignored(self, conn, ing):
        ing.prompt("codex", "c1", 1000, ext_id="t1")
        ing.prompt("codex", "c1", 7000, ext_id="t2")
        with conn:
            conn.execute("update agent_turns set ended_at = null, end_reason = null")
        assert ing.turn_end("codex", "c1", 9000, "complete", ext_id="zzz") is False

    def test_closed_turn_without_ext_id_is_not_duplicated_on_reread(self, conn, ing):
        ing.prompt("codex", "c1", 1000)
        ing.turn_end("codex", "c1", 5000, "complete")
        ing.prompt("codex", "c1", 1000)  # crash mid-file, the same line is read again
        assert len(turns(conn, "c1")) == 1

    def test_next_prompt_closes_previous(self, conn, ing):
        ing.prompt("claude", "s1", 1000)
        ing.prompt("claude", "s1", 1000 + 2 * MIN)
        assert turns(conn, "s1") == [(1000, 1000 + 2 * MIN, "next_prompt", None),
                                     (1000 + 2 * MIN, None, None, None)]

    def test_end_without_open_turn_is_ignored(self, conn, ing):
        ing.turn_end("claude", "s1", 5000, "complete")
        assert turns(conn, "s1") == []

    def test_second_end_does_not_change_closed_turn(self, conn, ing):
        ing.prompt("claude", "s1", 1000)
        ing.turn_end("claude", "s1", 5000, "complete")
        ing.turn_end("claude", "s1", 5150, "complete")
        assert turns(conn, "s1") == [(1000, 5000, "complete", None)]

    def test_interrupted(self, conn, ing):
        ing.prompt("codex", "c1", 1000, ext_id="t1")
        ing.turn_end("codex", "c1", 3000, "interrupted", ext_id="t1")
        assert turns(conn, "c1")[0][2] == "interrupted"

    def test_end_by_ext_id_closes_that_turn_only(self, conn, ing):
        ing.prompt("codex", "c1", 1000, ext_id="t1")
        ing.prompt("codex", "c1", 1000 + MIN, ext_id="t2")
        ing.turn_end("codex", "c1", 1000 + 2 * MIN, "complete", ext_id="t2")
        assert turns(conn, "c1")[1][1:3] == (1000 + 2 * MIN, "complete")

    def test_unknown_ext_id_with_single_open_turn_closes_it(self, conn, ing):
        ing.prompt("claude", "s1", 1000, ext_id="p1")
        ing.turn_end("claude", "s1", 4000, "complete", ext_id="other")
        assert turns(conn, "s1")[0][1:3] == (4000, "complete")

    def test_end_before_start_is_ignored(self, conn, ing):
        ing.prompt("claude", "s1", 5000)
        ing.turn_end("claude", "s1", 4000, "complete")
        assert turns(conn, "s1")[0][1] is None

    def test_expire_after_60_minutes(self, conn, ing):
        ing.prompt("claude", "s1", 1000)
        ing.prompt("claude", "s2", 1000 + 30 * MIN)
        assert ing.expire(now=1000 + 61 * MIN) == 1
        assert turns(conn, "s1") == [(1000, 1000 + 60 * MIN, "timeout", None)]
        assert turns(conn, "s2")[0][1] is None

    def test_late_end_is_capped_at_60_minutes(self, conn, ing):
        """技术方案 6.3：等待期最长 60 分钟。结束事件来得晚（例如补读历史）也按 60 分钟截断。"""
        ing.prompt("claude", "s1", 0)
        ing.turn_end("claude", "s1", 90 * MIN, "complete")
        assert turns(conn, "s1") == [(0, 60 * MIN, "timeout", None)]

    def test_late_next_prompt_is_capped(self, conn, ing):
        ing.prompt("claude", "s1", 0)
        ing.prompt("claude", "s1", 120 * MIN)
        assert turns(conn, "s1")[0] == (0, 60 * MIN, "timeout", None)

    def test_end_after_timeout_does_not_reopen(self, conn, ing):
        ing.prompt("claude", "s1", 0)
        ing.expire(now=61 * MIN)
        assert ing.turn_end("claude", "s1", 62 * MIN, "complete") is False

    def test_prompt_only_if_idle(self, conn, ing):
        ing.prompt("claude", "s1", 1000)
        ing.prompt("claude", "s1", 1000 + MIN, only_if_idle=True)  # queued message
        assert len(turns(conn, "s1")) == 1
        ing.turn_end("claude", "s1", 1000 + 2 * MIN, "complete")
        ing.prompt("claude", "s1", 1000 + 3 * MIN, only_if_idle=True)
        assert len(turns(conn, "s1")) == 2

    def test_session_end_interrupts_open_turn(self, conn, ing):
        ing.prompt("claude", "s1", 1000)
        ing.session_end("claude", "s1", 9000)
        assert turns(conn, "s1") == [(1000, 9000, "interrupted", None)]

    def test_a5_wait_period_recorded(self, conn, ing, work):
        """验收 A5 数据部分：发消息后 Agent 执行 5 分钟 → 一段 5 分钟的等待期。"""
        ing.prompt("claude", "s1", 0, cwd=str(work))
        ing.turn_end("claude", "s1", 5 * MIN, "complete")
        [(start, end, reason, _)] = turns(conn, "s1")
        assert end - start == 5 * MIN and reason == "complete"
