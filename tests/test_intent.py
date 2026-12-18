from __future__ import annotations

from datetime import date, timedelta

import pytest

from attn import intent, store

DAY = date(2026, 12, 14)
MIN = 60_000
H = 3600_000


def _proj(conn, path: str, name: str) -> int:
    return store.get_or_create_project(conn, path, name, "imported").id


def _seg(conn, start: int, project: int | None, kind: str = "engaged", minutes: int = 5) -> None:
    with conn:
        conn.execute("insert into focus_segments (started_at, ended_at, kind, app, project_id, match_level) "
                     "values (?, ?, ?, 'x', ?, 'project')", (start, start + minutes * MIN, kind, project))


def test_prompt_needed_after_first_engaged_segment(conn):
    s0, _ = store.day_bounds(DAY)
    assert not intent.needs_prompt(conn, DAY)
    _seg(conn, s0 + H, None, kind="idle")
    assert not intent.needs_prompt(conn, DAY)
    _seg(conn, s0 + 2 * H, None)
    assert intent.needs_prompt(conn, DAY)


def test_segment_before_five_belongs_to_previous_day(conn):
    s0, _ = store.day_bounds(DAY)
    _seg(conn, s0 - 30 * MIN, None, minutes=10)  # 04:30-04:40
    assert not intent.needs_prompt(conn, DAY)


def test_no_prompt_once_declared_or_skipped(conn):
    s0, _ = store.day_bounds(DAY)
    a = _proj(conn, "c:\\a", "A")
    _seg(conn, s0 + H, a)
    intent.declare(conn, DAY, a, None, now=s0 + H)
    assert not intent.needs_prompt(conn, DAY)
    nxt = DAY + timedelta(days=1)
    n0, _ = store.day_bounds(nxt)
    _seg(conn, n0 + H, a)
    intent.skip(conn, nxt, now=n0 + H)
    assert not intent.needs_prompt(conn, nxt)
    assert intent.get(conn, nxt).skipped


def test_declare_requires_main_and_distinct_side(conn):
    a = _proj(conn, "c:\\a", "A")
    with pytest.raises(ValueError):
        intent.declare(conn, DAY, None, a, now=1)
    with pytest.raises(ValueError):
        intent.declare(conn, DAY, a, a, now=1)
    with pytest.raises(ValueError):
        intent.declare(conn, DAY, 999, None, now=1)


def test_redeclare_overwrites_and_skip_does_not(conn):
    a, b = _proj(conn, "c:\\a", "A"), _proj(conn, "c:\\b", "B")
    intent.declare(conn, DAY, a, None, now=1)
    intent.declare(conn, DAY, b, a, now=2)
    got = intent.get(conn, DAY)
    assert (got.main_project_id, got.side_project_id, got.skipped) == (b, a, False)
    intent.skip(conn, DAY, now=3)
    assert intent.get(conn, DAY).main_project_id == b


def test_redeclare_after_skip(conn):
    a = _proj(conn, "c:\\a", "A")
    intent.skip(conn, DAY, now=1)
    intent.declare(conn, DAY, a, None, now=2)
    got = intent.get(conn, DAY)
    assert got.main_project_id == a and not got.skipped


def test_recent_projects_last_seven_days_without_scratch(conn):
    s0, _ = store.day_bounds(DAY)
    a, b, old = _proj(conn, "c:\\a", "A"), _proj(conn, "c:\\b", "B"), _proj(conn, "c:\\o", "Old")
    _proj(conn, "c:\\never", "Never")
    scratch = store.scratch_project(conn).id
    _seg(conn, s0 - 2 * 24 * H, a)
    _seg(conn, s0 - 1 * 24 * H, b)
    _seg(conn, s0 - 9 * 24 * H, old)
    _seg(conn, s0 - 1 * 24 * H, scratch)
    with conn:
        conn.execute("insert into sessions values ('s1','claude',?,NULL,NULL,?,?)",
                     (old, s0 - 9 * 24 * H, s0 - 3 * 24 * H))
    got = intent.recent_projects(conn, now=s0 + H)
    assert [p.name for p in got] == ["B", "A", "Old"]  # most recent first


def test_popup_model_has_yesterday_report_and_choices(conn):
    s0, _ = store.day_bounds(DAY)
    a = _proj(conn, "c:\\a", "Alpha")
    _seg(conn, s0 - 20 * H, a, minutes=30)
    model = intent.popup_model(conn, DAY, now=s0 + H)
    assert "12月13日复盘" in model.yesterday_report and "Alpha" in model.yesterday_report
    assert [p.name for p in model.choices] == ["Alpha"]
    assert model.day == DAY
