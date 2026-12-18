from __future__ import annotations

from datetime import date, datetime

import pytest

from attn import metrics, store
from attn.metrics import Facts, Intent, ProjectFact, SegmentFact, TurnFact

DAY = date(2026, 12, 14)
MIN = 60_000


def t(h: int, m: int = 0, s: int = 0, day: date = DAY) -> int:
    return int(datetime(day.year, day.month, day.day, h, m, s).timestamp() * 1000)


def seg(start: int, minutes: float, project: int | None, session: str | None = None,
        kind: str = "engaged") -> SegmentFact:
    return SegmentFact(start, start + int(minutes * MIN), kind, session, project)


OLD = t(0, day=date(2026, 12, 1))
PROJECTS = {
    1: ProjectFact(1, "A", "normal", "imported", OLD),
    2: ProjectFact(2, "B", "normal", "imported", OLD),
    3: ProjectFact(3, "C", "normal", "discovered", t(11)),       # new today
    4: ProjectFact(4, "D", "normal", "discovered", t(15)),       # new today
    5: ProjectFact(5, store.SCRATCH_NAME, "scratch", "discovered", t(10)),
    6: ProjectFact(6, "E", "normal", "discovered", t(9, day=date(2026, 12, 13))),  # new yesterday
}


def facts(segments=(), turns=(), intent=None) -> Facts:
    return Facts(DAY, list(segments), list(turns), PROJECTS, intent)


class TestTime:
    def test_engaged_time_per_project(self):
        m = metrics.compute(facts([seg(t(9), 30, 1, "a1"), seg(t(9, 30), 10, 2, "b1"),
                                   seg(t(9, 40), 20, 1, "a2"), seg(t(10), 15, None, kind="idle")]))
        assert m.engaged_ms_by_project == {1: 50 * MIN, 2: 10 * MIN}
        assert m.engaged_ms_total == 60 * MIN
        assert m.projects_touched == 2

    def test_app_level_engagement_counts_in_total_only(self):
        m = metrics.compute(facts([seg(t(9), 10, None, None)]))
        assert m.engaged_ms_total == 10 * MIN and m.projects_touched == 0
        assert m.engaged_ms_unattributed == 10 * MIN

    def test_a10_segments_clipped_to_day_bounds(self):
        """验收 A10：凌晨 2 点的工作计入前一天；跨 05:00 的片段按分界切开。"""
        next_day = date(2026, 12, 15)
        early = seg(t(2, day=next_day), 30, 1, "a1")            # belongs to DAY
        crossing = seg(t(4, 30, day=next_day), 60, 2, "b1")     # 30 min DAY, 30 min next day
        before = seg(t(4, 0), 30, 1, "a1")                      # 04:00-04:30 on DAY -> previous day
        m = metrics.compute(facts([before, early, crossing]))
        assert m.engaged_ms_by_project == {1: 30 * MIN, 2: 30 * MIN}

    def test_main_line_share(self):
        m = metrics.compute(facts([seg(t(9), 45, 1, "a1"), seg(t(10), 55, 2, "b1")],
                                  intent=Intent(1, None, False)))
        assert m.main_share == pytest.approx(0.45)
        assert m.intent_declared

    def test_no_intent(self):
        m = metrics.compute(facts([seg(t(9), 10, 1, "a1")]))
        assert not m.intent_declared and m.main_share is None

    def test_skipped_intent_counts_as_not_declared(self):
        m = metrics.compute(facts([seg(t(9), 10, 1, "a1")], intent=Intent(None, None, True)))
        assert not m.intent_declared

    def test_empty_day(self):
        m = metrics.compute(facts())
        assert m.engaged_ms_total == 0 and m.projects_touched == 0 and m.main_share is None


class TestSwitches:
    def test_cross_and_same_project(self):
        m = metrics.compute(facts([
            seg(t(9), 10, 1, "a1"), seg(t(9, 10), 10, 1, "a2"),   # same-project
            seg(t(9, 20), 10, 2, "b1"),                          # cross
            seg(t(9, 30), 10, 1, "a2"),                          # cross
        ]))
        assert (m.cross_switches, m.same_switches) == (2, 1)

    def test_idle_and_outside_in_between_are_transparent(self):
        """技术方案 6.2：A → 浏览器 → A 不算切换。"""
        m = metrics.compute(facts([
            seg(t(9), 10, 1, "a1"), seg(t(9, 10), 3, None, kind="outside"),
            seg(t(9, 13), 10, 1, "a1"), seg(t(9, 23), 30, None, kind="idle"),
            seg(t(9, 53), 10, 2, "b1"),
        ]))
        assert (m.cross_switches, m.same_switches) == (1, 0)

    def test_c2_ten_known_cross_switches(self):
        """验收 C2 计算部分：人工制造 10 次跨项目切换 → 记 10 次。"""
        segs = [seg(t(9) + i * 5 * MIN, 5, 1 if i % 2 == 0 else 2, "a1" if i % 2 == 0 else "b1")
                for i in range(11)]
        assert metrics.compute(facts(segs)).cross_switches == 10

    def test_project_level_segments_without_session(self):
        m = metrics.compute(facts([seg(t(9), 10, 1, None), seg(t(9, 10), 10, 1, None),
                                   seg(t(9, 20), 10, 1, "a1")]))
        assert (m.cross_switches, m.same_switches) == (0, 1)

    def test_a1_rotating_three_sessions_one_project(self):
        """验收 A1：3 个会话轮流 → 1 个项目，切换都算同项目切换。"""
        segs = [seg(t(9) + i * 10 * MIN, 10, 1, f"a{i % 3}") for i in range(6)]
        m = metrics.compute(facts(segs))
        assert m.projects_touched == 1 and m.cross_switches == 0 and m.same_switches == 5


class TestLongestMainRun:
    def test_longest_run(self):
        m = metrics.compute(facts([
            seg(t(9), 20, 1, "a1"), seg(t(9, 20), 18, 1, "a2"),   # 38 min run
            seg(t(9, 38), 10, 2, "b1"),
            seg(t(9, 48), 25, 1, "a1"),
        ], intent=Intent(1, None, False)))
        assert m.longest_main_run_ms == 38 * MIN

    def test_short_outside_does_not_break_run(self):
        m = metrics.compute(facts([seg(t(9), 20, 1, "a1"), seg(t(9, 20), 2, None, kind="outside"),
                                   seg(t(9, 22), 20, 1, "a1")], intent=Intent(1, None, False)))
        assert m.longest_main_run_ms == 40 * MIN

    def test_idle_breaks_run(self):
        m = metrics.compute(facts([seg(t(9), 20, 1, "a1"), seg(t(9, 20), 10, None, kind="idle"),
                                   seg(t(9, 30), 15, 1, "a1")], intent=Intent(1, None, False)))
        assert m.longest_main_run_ms == 20 * MIN

    def test_no_main_line(self):
        assert metrics.compute(facts([seg(t(9), 20, 1, "a1")])).longest_main_run_ms is None


class TestNewProjects:
    def test_new_projects_today(self):
        m = metrics.compute(facts([seg(t(11), 5, 3, "c1"), seg(t(15), 5, 4, "d1"),
                                   seg(t(16), 5, 5, None), seg(t(17), 5, 6, "e1")]))
        assert m.new_projects == [3, 4]  # scratch, imported and yesterday's are excluded

    def test_new_project_without_engagement_still_counts(self):
        """新项目以 first_seen_at 为准，即使当天没有前台投入。"""
        assert metrics.compute(facts()).new_projects == [3, 4]


class TestWaits:
    def test_destinations(self):
        segs = [
            seg(t(10), 5, 1, "a1"),                  # same project as the waiting session
            seg(t(10, 5), 5, None, kind="idle"),
            seg(t(11), 3, 2, "b1"),                  # existing project
            seg(t(12), 5, 3, "c1"),                  # new project (first seen 11:00)
            seg(t(13), 5, 1, "a1"),
        ]
        turns = [
            TurnFact("a1", 1, t(10), t(10, 5)),     # stayed in A -> same
            TurnFact("a1", 1, t(10, 5), t(10, 10)), # only idle -> idle
            TurnFact("a1", 1, t(11), t(11, 5)),     # B -> existing
            TurnFact("a1", 1, t(12), t(12, 10)),    # C -> new
            TurnFact("a1", 1, t(13), t(13, 0, 20)), # 20 s -> too short, ignored
        ]
        m = metrics.compute(facts(segs, turns))
        assert m.wait_destinations == {"same": 1, "idle": 1, "existing": 1, "new": 1}
        assert m.waits_counted == 4

    def test_priority_new_over_existing_over_same(self):
        segs = [seg(t(10), 2, 1, "a1"), seg(t(10, 2), 2, 2, "b1"), seg(t(10, 4), 2, 3, "c1")]
        m = metrics.compute(facts(segs, [TurnFact("a1", 1, t(10), t(10, 6))]))
        assert m.wait_destinations == {"new": 1}
        assert m.wait_new_projects == [3]

    def test_scratch_project_counts_as_existing(self):
        segs = [seg(t(10), 5, 5, None)]
        m = metrics.compute(facts(segs, [TurnFact("a1", 1, t(10), t(10, 5))]))
        assert m.wait_destinations == {"existing": 1}

    def test_open_turn_is_ignored(self):
        m = metrics.compute(facts([seg(t(10), 5, 2, "b1")], [TurnFact("a1", 1, t(10), None)]))
        assert m.waits_counted == 0

    def test_unresolved_waiting_session_compares_by_session(self):
        segs = [seg(t(10), 5, None, "x1")]
        m = metrics.compute(facts(segs, [TurnFact("x1", None, t(10), t(10, 5))]))
        assert m.wait_destinations == {"same": 1}

    def test_c3_three_known_waits(self):
        """验收 C3 计算部分：3 段已知等待期都被记录，去向分类正确。"""
        segs = [seg(t(14), 4, 2, "b1"), seg(t(15), 4, 1, "a2"), seg(t(16), 4, None, kind="outside")]
        turns = [TurnFact("a1", 1, t(14), t(14, 4)), TurnFact("a1", 1, t(15), t(15, 4)),
                 TurnFact("a1", 1, t(16), t(16, 4))]
        m = metrics.compute(facts(segs, turns))
        assert m.wait_destinations == {"existing": 1, "same": 1, "idle": 1}

    def test_turn_started_on_previous_day_is_excluded(self):
        prev = date(2026, 12, 13)
        m = metrics.compute(facts([seg(t(9), 5, 2, "b1")], [TurnFact("a1", 1, t(23, day=prev), t(23, 5, day=prev))]))
        assert m.waits_counted == 0


class TestReviewFixes:
    def test_waiting_inside_new_project_itself_is_same(self):
        """今天新开的项目 C，在 C 里等 Agent 时一直留在 C → same，不是"开了新项目"。"""
        m = metrics.compute(facts([seg(t(12), 5, 3, "c1")], [TurnFact("c1", 3, t(12), t(12, 5))]))
        assert m.wait_destinations == {"same": 1} and m.wait_new_projects == []

    def test_wait_crossing_day_end_sees_segments_after_boundary(self):
        nxt = date(2026, 12, 15)
        m = metrics.compute(facts([seg(t(5, 2, day=nxt), 5, 2, "b1")],
                                  [TurnFact("a1", 1, t(4, 50, day=nxt), t(5, 10, day=nxt))]))
        assert m.wait_destinations == {"existing": 1}
        assert m.engaged_ms_total == 0  # time after 05:00 belongs to the next day

    def test_consecutive_short_outsides_break_run(self):
        m = metrics.compute(facts([seg(t(9), 20, 1, "a1"), seg(t(9, 20), 3, None, kind="outside"),
                                   seg(t(9, 23), 3, None, kind="outside"), seg(t(9, 26), 20, 1, "a1")],
                                  intent=Intent(1, None, False)))
        assert m.longest_main_run_ms == 20 * MIN

    def test_gap_without_records_breaks_run(self):
        m = metrics.compute(facts([seg(t(9), 20, 1, "a1"), seg(t(9, 40), 20, 1, "a1")],
                                  intent=Intent(1, None, False)))
        assert m.longest_main_run_ms == 20 * MIN

    def test_small_gap_keeps_run(self):
        m = metrics.compute(facts([seg(t(9), 20, 1, "a1"), seg(t(9, 20, 10), 20, 1, "a1")],
                                  intent=Intent(1, None, False)))
        assert m.longest_main_run_ms == 40 * MIN

    def test_unattributed_engaged_segment_is_transparent_for_switches(self):
        m = metrics.compute(facts([seg(t(9), 10, 1, "a1"), seg(t(9, 10), 5, None),
                                   seg(t(9, 15), 10, 1, "a1"), seg(t(9, 25), 5, None),
                                   seg(t(9, 30), 10, 2, "b1")]))
        assert (m.cross_switches, m.same_switches) == (1, 0)

    def test_deleted_main_project_still_declared(self):
        m = metrics.compute(facts([seg(t(9), 10, 1, "a1")], intent=Intent(None, 2, False)))
        assert m.intent_declared and m.main_project_id is None and m.side_project_id == 2
        assert m.main_share is None and m.longest_main_run_ms is None


class TestLoadFromStore:
    def test_load_facts_reads_segments_after_day_end(self, conn):
        _, end = store.day_bounds(DAY)
        with conn:
            conn.execute("insert into focus_segments (started_at, ended_at, kind, app, match_level) "
                         "values (?, ?, 'engaged', 'x', 'app')", (end + 10 * MIN, end + 15 * MIN))
        f = metrics.load_facts(conn, DAY)
        assert [s.start for s in f.segments] == [end + 10 * MIN]

    def test_load_facts_roundtrip(self, conn):
        p = store.get_or_create_project(conn, "c:\\a", "A", "imported")
        with conn:
            conn.execute("insert into sessions values ('a1','claude',?,NULL,NULL,0,0)", (p.id,))
            conn.execute("insert into focus_segments (started_at, ended_at, kind, app, session_id, project_id, match_level) "
                         "values (?, ?, 'engaged', 'x', 'a1', ?, 'session')", (t(9), t(9, 30), p.id))
            conn.execute("insert into agent_turns (session_id, started_at, ended_at, end_reason) values ('a1', ?, ?, 'complete')",
                         (t(9), t(9, 5)))
            conn.execute("insert into daily_intent values (?, ?, NULL, ?, 0)", (DAY.isoformat(), p.id, t(8)))
        f = metrics.load_facts(conn, DAY)
        assert len(f.segments) == 1 and len(f.turns) == 1 and f.turns[0].project_id == p.id
        assert f.intent == Intent(p.id, None, False)
        assert metrics.compute(f).main_share == 1.0
