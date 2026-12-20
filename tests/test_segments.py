from __future__ import annotations

from pathlib import Path

import pytest

from attn import resolver, segments
from attn.foreground import Sample
from attn.ingest import Ingest

S = 1000  # one second in ms
WT = "WindowsTerminal.exe"


def seg_rows(conn) -> list[tuple]:
    rows = conn.execute("select started_at, ended_at, kind, app, session_id, project_id, match_level "
                        "from focus_segments order by started_at")
    return [tuple(r) for r in rows]


@pytest.fixture
def world(conn, tmp_path: Path, monkeypatch):
    """Two repos; repo A has Claude sessions a1, a2; repo B has Claude b1 and Codex cb."""
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
    a, b = tmp_path / "repoA", tmp_path / "repoB"
    a.mkdir()
    b.mkdir()
    ing = Ingest(conn)
    ing.touch("claude", "a1", 0, cwd=str(a), title="Fix login")
    ing.touch("claude", "a2", 0, cwd=str(a), title="Write docs")
    ing.touch("claude", "b1", 0, cwd=str(b), title="Tune parser")
    ing.touch("codex", "cb", 0, cwd=str(b))
    pa = conn.execute("select project_id from sessions where id='a1'").fetchone()[0]
    pb = conn.execute("select project_id from sessions where id='b1'").fetchone()[0]
    return {"ing": ing, "pa": pa, "pb": pb, "a": a, "b": b}


def run(conn, samples: list[Sample], end: int | None = None) -> segments.SegmentBuilder:
    b = segments.SegmentBuilder(conn)
    for s in samples:
        b.add(s)
    b.flush(end if end is not None else samples[-1].ts + S)
    return b


def wt(ts_s: int, title: str, idle: float = 0.0) -> Sample:
    return Sample(ts_s * S, WT, title, idle)


class TestMatcher:
    def test_terminal_title_matches_session(self, conn, world):
        m = segments.Matcher(conn).match(wt(1, "✳ Fix login"))
        assert m == segments.Match("engaged", WT, "a1", world["pa"], "session", "claude_title")

    def test_running_spinner_matches_too(self, conn, world):
        assert segments.Matcher(conn).match(wt(1, "◐ Tune parser")).session_id == "b1"

    def test_unmatched_claude_title_never_borrows_a_recent_prompt(self, conn, world):
        world["ing"].prompt("claude", "b1", 500)
        m = segments.Matcher(conn).match(wt(1, "✳ Claude Code"))
        assert (m.kind, m.session_id, m.project_id, m.match_level) == ("engaged", None, None, "app")
        assert m.source == "claude_unmatched"

    def test_plain_terminal_is_outside(self, conn, world):
        assert segments.Matcher(conn).match(wt(1, "C:\\WINDOWS\\system32\\cmd.exe")).kind == "outside"

    def test_idle_threshold(self, conn, world):
        m = segments.Matcher(conn, idle_threshold_s=300)
        assert m.match(wt(1, "✳ Fix login", idle=299)).kind == "engaged"
        assert m.match(wt(1, "✳ Fix login", idle=300)).kind == "idle"

    def test_codex_desktop_without_route_never_uses_latest_prompt(self, conn, world):
        world["ing"].prompt("codex", "cb", 500)
        m = segments.Matcher(conn).match(Sample(S, "Codex.exe", "Codex", 0))
        assert (m.session_id, m.project_id, m.match_level) == (None, None, "app")

    def test_codex_without_sessions_is_app_level(self, conn):
        m = segments.Matcher(conn).match(Sample(S, "Codex.exe", "Codex", 0))
        assert (m.kind, m.match_level, m.project_id) == ("engaged", "app", None)

    def test_editor_folder_maps_to_project(self, conn, world):
        m = segments.Matcher(conn).match(Sample(S, "Code.exe", "x.py - repoB - Visual Studio Code", 0))
        assert (m.kind, m.project_id, m.match_level, m.session_id) == ("engaged", world["pb"], "project", None)

    def test_editor_unknown_folder_is_outside(self, conn, world):
        m = segments.Matcher(conn).match(Sample(S, "Code.exe", "x.py - other - Visual Studio Code", 0))
        assert m.kind == "outside"

    def test_other_app_is_outside(self, conn, world):
        assert segments.Matcher(conn).match(Sample(S, "chrome.exe", "Fix login", 0)).kind == "outside"

    def test_duplicate_titles_only_report_a_shared_project(self, conn, world):
        world["ing"].touch("claude", "a3", 0, cwd=str(world["a"]), title="Fix login")
        world["ing"].prompt("claude", "a3", 9000)
        m = segments.Matcher(conn).match(wt(10, "✳ Fix login"))
        assert (m.session_id, m.project_id, m.match_level) == (None, world["pa"], "project")
        world["ing"].touch("claude", "b2", 0, cwd=str(world["b"]), title="Fix login")
        m = segments.Matcher(conn).match(wt(10, "✳ Fix login"))
        assert (m.session_id, m.project_id, m.match_level) == (None, None, "app")

    def test_title_cache_sees_new_titles(self, conn, world):
        m = segments.Matcher(conn)
        assert m.match(wt(1, "✳ New thing")).match_level != "session"
        world["ing"].touch("claude", "a1", 2 * S, title="New thing")
        m.refresh()
        assert m.match(wt(3, "✳ New thing")).session_id == "a1"


class TestBuilder:
    def test_consecutive_samples_merge(self, conn, world):
        run(conn, [wt(i, "✳ Fix login") for i in range(10)])
        assert seg_rows(conn) == [(0, 10 * S, "engaged", WT, "a1", world["pa"], "session")]

    def test_a1_same_project_switches(self, conn, world):
        """验收 A1：同一仓库 3 个会话轮流用 → 1 个项目 3 个会话，片段按会话切开。"""
        samples = ([wt(i, "✳ Fix login") for i in range(0, 20)]
                   + [wt(i, "✳ Write docs") for i in range(20, 40)]
                   + [wt(i, "✳ Fix login") for i in range(40, 60)])
        run(conn, samples)
        rows = seg_rows(conn)
        assert [r[4] for r in rows] == ["a1", "a2", "a1"]
        assert {r[5] for r in rows} == {world["pa"]}

    def test_a3_cross_project_switches(self, conn, world):
        """验收 A3：两个仓库的会话来回切。"""
        samples = []
        for k in range(4):
            title = "✳ Fix login" if k % 2 == 0 else "◐ Tune parser"
            samples += [wt(k * 30 + i, title) for i in range(30)]
        run(conn, samples)
        assert [r[5] for r in seg_rows(conn)] == [world["pa"], world["pb"], world["pa"], world["pb"]]

    def test_a4_only_operated_session_counts(self, conn, world):
        """验收 A4：开着 5 个会话只操作 1 个 → 只有这个会话有投入片段。"""
        run(conn, [wt(i, "✳ Write docs") for i in range(60)])
        engaged = [r for r in seg_rows(conn) if r[2] == "engaged"]
        assert {r[4] for r in engaged} == {"a2"}

    def test_a8_away_is_idle(self, conn, world):
        """验收 A8：离开 20 分钟，这段不计入任何项目。"""
        samples = [wt(i, "✳ Fix login", idle=float(i)) for i in range(0, 1200 + 60)]
        run(conn, samples)
        rows = seg_rows(conn)
        engaged = sum(r[1] - r[0] for r in rows if r[2] == "engaged")
        idle = [r for r in rows if r[2] == "idle"]
        assert engaged == 300 * S
        assert idle and idle[0][4] is None and idle[0][5] is None

    def test_short_leave_is_not_credited_to_session(self, conn, world):
        samples = ([wt(i, "✳ Fix login") for i in range(0, 30)]
                   + [Sample(i * S, "chrome.exe", "x", 0) for i in range(30, 33)]
                   + [wt(i, "✳ Fix login") for i in range(33, 60)])
        run(conn, samples)
        assert [(r[0], r[1], r[2]) for r in seg_rows(conn)] == [
            (0, 30 * S, "engaged"), (30 * S, 33 * S, "outside"), (33 * S, 60 * S, "engaged")]

    def test_three_second_visit_is_kept(self, conn, world):
        samples = ([wt(i, "✳ Fix login") for i in range(0, 30)]
                   + [wt(i, "✳ Write docs") for i in range(30, 33)]
                   + [wt(i, "◐ Tune parser") for i in range(33, 60)])
        run(conn, samples)
        assert [(r[0], r[1], r[4]) for r in seg_rows(conn)] == [
            (0, 30 * S, "a1"), (30 * S, 33 * S, "a2"), (33 * S, 60 * S, "b1")]

    def test_gap_in_sampling_closes_segment(self, conn, world):
        """采样中断（睡眠 / 关机）：片段在最后一个采样后结束，不跨过空档。"""
        samples = [wt(i, "✳ Fix login") for i in range(0, 10)] + [wt(i, "✳ Fix login") for i in range(500, 510)]
        run(conn, samples)
        rows = seg_rows(conn)
        assert [(r[0], r[1]) for r in rows] == [(0, 10 * S), (500 * S, 510 * S)]

    def test_open_segment_is_persisted_and_extended(self, conn, world):
        b = segments.SegmentBuilder(conn)
        for i in range(10):
            b.add(wt(i, "✳ Fix login"))
        b.checkpoint()
        assert seg_rows(conn) == [(0, 10 * S, "engaged", WT, "a1", world["pa"], "session")]
        for i in range(10, 20):
            b.add(wt(i, "✳ Fix login"))
        b.checkpoint()
        assert seg_rows(conn) == [(0, 20 * S, "engaged", WT, "a1", world["pa"], "session")]

    def test_single_sample_can_be_checkpointed(self, conn, world):
        b = segments.SegmentBuilder(conn)
        for i in range(30):
            b.add(wt(i, "✳ Fix login"))
        b.add(Sample(30 * S, "chrome.exe", "x", 0))
        b.checkpoint()
        assert [r[2] for r in seg_rows(conn)] == ["engaged", "outside"]

    def test_titles_never_stored(self, conn, world):
        run(conn, [wt(i, "✳ Fix login") for i in range(10)] + [Sample(10 * S, "chrome.exe", "Bank account 1234", 0)])
        dump = str([tuple(r) for r in conn.execute("select * from focus_segments")])
        assert "Bank account" not in dump and "Fix login" not in dump

    def test_none_samples_are_gaps(self, conn, world):
        b = segments.SegmentBuilder(conn)
        b.add(wt(0, "✳ Fix login"))
        b.add(None)
        b.flush(1 * S)
        assert len(seg_rows(conn)) == 1
