from __future__ import annotations

import re
from datetime import date

from attn import report, store
from attn.metrics import DayMetrics

MIN = 60_000
DAY = date(2026, 12, 14)
NAMES = {1: "A", 2: "B", 3: "C", 4: "D", 5: store.SCRATCH_NAME}


def dm(**kw) -> DayMetrics:
    base = dict(
        day=DAY, engaged_ms_total=330 * MIN, engaged_ms_by_project={1: 150 * MIN, 2: 90 * MIN, 3: 60 * MIN, 4: 30 * MIN},
        engaged_ms_unattributed=0, projects_touched=4, intent_declared=True, main_project_id=1,
        side_project_id=None, main_share=150 / 330, new_projects=[3, 4], cross_switches=23,
        same_switches=7, longest_main_run_ms=38 * MIN, waits_counted=14,
        wait_destinations={"same": 3, "existing": 7, "new": 2, "idle": 2}, wait_new_projects=[3, 4],
    )
    base.update(kw)
    return DayMetrics(**base)


def test_prd_example_shape():
    """PRD 第 6 节示例的各项事实都在。"""
    text = report.render(dm(), NAMES)
    assert "主线是 A" in text
    assert "4 个项目" in text and "5.5 小时" in text
    assert "A 占 45%" in text
    assert "跨项目切换 23 次" in text and "同项目切换 7 次" in text
    assert "最长连续待了 38 分钟" in text
    assert "9 次切去了别的项目" in text and "2 次开了新项目 C 和 D" in text
    assert "今天新开了 2 个项目：C、D" in text


def test_b5_no_scores_or_judgement():
    """验收 B5：只有事实和数字，没有评分。"""
    text = report.render(dm(), NAMES)
    for word in ("分数", "评分", "得分", "优秀", "良好", "不错", "太", "应该", "建议", "/100", "★"):
        assert word not in text


def test_undeclared_main_line():
    """验收 B2：跳过开工声明，复盘标注"未声明主线"。"""
    text = report.render(dm(intent_declared=False, main_project_id=None, main_share=None,
                            longest_main_run_ms=None), NAMES)
    assert "未声明主线" in text
    assert "占" not in text.split("\n")[0]
    assert "最长连续" not in text


def test_side_line_mentioned():
    text = report.render(dm(side_project_id=2), NAMES)
    assert "副线是 B" in text


def test_per_project_breakdown_sorted_with_minutes():
    text = report.render(dm(), NAMES)
    lines = [l for l in text.splitlines() if l.startswith("  ")]
    assert lines[:4] == ["  A  2小时30分（45%）", "  B  1小时30分（27%）", "  C  1小时（18%）", "  D  30分（9%）"]


def test_scratch_project_listed_by_name():
    text = report.render(dm(engaged_ms_by_project={1: 60 * MIN, 5: 30 * MIN}, projects_touched=2,
                            engaged_ms_total=90 * MIN, main_share=60 / 90, new_projects=[],
                            wait_new_projects=[], wait_destinations={}), NAMES)
    assert store.SCRATCH_NAME in text


def test_unattributed_time_shown():
    text = report.render(dm(engaged_ms_unattributed=12 * MIN), NAMES)
    assert "未归类 12分" in text


def test_empty_day():
    text = report.render(dm(engaged_ms_total=0, engaged_ms_by_project={}, projects_touched=0,
                            main_share=0.0, new_projects=[], cross_switches=0, same_switches=0,
                            longest_main_run_ms=0, waits_counted=0, wait_destinations={},
                            wait_new_projects=[]), NAMES)
    assert "没有记录到投入时间" in text


def test_wait_breakdown_lists_all_four_categories():
    text = report.render(dm(), NAMES)
    assert re.search(r"留在同项目 3.*切到已有项目 7.*开了新项目 2.*闲置或离开 2", text)


def test_no_waits():
    text = report.render(dm(waits_counted=0, wait_destinations={}, wait_new_projects=[]), NAMES)
    assert "没有超过 30 秒的等待" in text


def test_unknown_project_id_has_fallback_name():
    text = report.render(dm(engaged_ms_by_project={99: 10 * MIN}, projects_touched=1, main_project_id=99,
                            engaged_ms_total=10 * MIN, main_share=1.0, new_projects=[], wait_new_projects=[]), {})
    assert "项目#99" in text


def test_deleted_main_project_is_stated():
    text = report.render(dm(main_project_id=None, main_share=None, longest_main_run_ms=None,
                            side_project_id=2), NAMES)
    assert "主线项目已删除" in text and "未声明主线" not in text and "副线是 B" in text


def test_zero_main_run_still_reported():
    text = report.render(dm(engaged_ms_by_project={2: 60 * MIN}, engaged_ms_total=60 * MIN,
                            projects_touched=1, main_share=0.0, longest_main_run_ms=0), NAMES)
    assert "A 占 0%" in text and "在 A 上最长连续待了 0 分钟" in text


def test_only_unattributed_time_says_so():
    text = report.render(dm(engaged_ms_by_project={}, engaged_ms_unattributed=12 * MIN,
                            engaged_ms_total=12 * MIN, projects_touched=0, main_share=0.0,
                            longest_main_run_ms=0), NAMES)
    assert "其中未归类 12分" in text.splitlines()[1]


def test_waits_reported_even_without_engaged_time():
    text = report.render(dm(engaged_ms_total=0, engaged_ms_by_project={}, projects_touched=0,
                            main_share=0.0, longest_main_run_ms=0, new_projects=[],
                            waits_counted=2, wait_destinations={"idle": 2}, wait_new_projects=[]), NAMES)
    assert "没有记录到投入时间" in text and "闲置或离开 2 次" in text


def test_format_duration():
    assert report.fmt_duration(0) == "0分"
    assert report.fmt_duration(59_000) == "1分"  # rounded, never shows seconds
    assert report.fmt_duration(61 * MIN) == "1小时1分"
    assert report.fmt_duration(120 * MIN) == "2小时"


def test_day_report_from_db(conn):
    p = store.get_or_create_project(conn, "c:\\a", "Alpha", "imported")
    s0, _ = store.day_bounds(DAY)
    with conn:
        conn.execute("insert into sessions values ('a1','claude',?,NULL,NULL,0,0)", (p.id,))
        conn.execute("insert into focus_segments (started_at, ended_at, kind, app, session_id, project_id, match_level) "
                     "values (?, ?, 'engaged', 'x', 'a1', ?, 'session')", (s0 + 4 * 3600_000, s0 + 5 * 3600_000, p.id))
    text = report.day_report(conn, DAY)
    assert "12月14日" in text and "Alpha" in text and "1 个项目" in text
