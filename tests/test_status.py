"""实时状态 window / `attn status`: what attnd sees right now."""
from __future__ import annotations

from datetime import date

import pytest

from attn import live, status, store
from attn.collect import PollResult
from attn.foreground import Sample
from attn.segments import Match

DAY = date(2026, 12, 14)
S = 1000
MIN = 60_000
H = 3600_000
WT = "WindowsTerminal.exe"


def _proj(conn, name: str) -> int:
    return store.create_project(conn, name, "imported", f"c:\\{name}").id


def _session(conn, sid: str, pid: int | None, title: str | None = None) -> None:
    with conn:
        conn.execute("insert into sessions (id, tool, project_id, title, started_at, last_seen_at) "
                     "values (?, 'claude', ?, ?, 0, 0)", (sid, pid, title))


def _seg(conn, start: int, ms: int, pid: int | None, sid: str | None = None, kind: str = "engaged",
         level: str | None = "session") -> None:
    with conn:
        conn.execute("insert into focus_segments (started_at, ended_at, kind, app, session_id, project_id, "
                     "match_level) values (?, ?, ?, ?, ?, ?, ?)", (start, start + ms, kind, WT, sid, pid, level))


def _turn(conn, sid: str, start: int, ms: int | None) -> None:
    with conn:
        conn.execute("insert into agent_turns (session_id, started_at, ended_at) values (?, ?, ?)",
                     (sid, start, None if ms is None else start + ms))


@pytest.fixture
def day0() -> int:
    return store.day_bounds(DAY)[0]


@pytest.fixture
def now(day0) -> int:
    return day0 + 3 * H


@pytest.fixture
def world(conn):
    a, b = _proj(conn, "Alpha"), _proj(conn, "Beta")
    _session(conn, "s-alpha-1", a, "Fix login")
    _session(conn, "s-alpha-2", a, None)
    _session(conn, "s-beta-1", b, "Write docs")
    return {"a": a, "b": b}


def _sample(now: int, **kw) -> dict:
    s = Sample(now, kw.pop("app", WT), kw.pop("title", "\u2733 Fix login"), kw.pop("idle", 3.0))
    m = Match(kw.pop("kind", "engaged"), s.app, kw.pop("sid", "s-alpha-1"), kw.pop("pid", None),
              kw.pop("level", "session"))
    return live.sample_snapshot(now, s, m, kw.pop("paused", False), kw.pop("threshold", 300))


# ---------------------------------------------------------------- formatting

@pytest.mark.parametrize("ms,text", [(0, "0秒"), (20 * S, "20秒"), (130 * S, "2分10秒"),
                                     (3 * MIN, "3分"), (H + 2 * MIN + 5 * S, "1小时2分")])
def test_fmt_elapsed(ms, text):
    assert status.fmt_elapsed(ms) == text


def test_session_label_prefers_title():
    assert status.session_label("abcdef123456", None) == "abcdef12"
    assert status.session_label("x", "t" * 40).endswith("\u2026")
    assert status.session_label(None, None) == ""


# ---------------------------------------------------------------- current

class TestCurrent:
    def test_no_sample_means_not_running(self, conn, now):
        text = status.render(status.build(conn, now, None, None, None))
        assert "attnd 没有在运行" in text

    def test_stale_sample(self, conn, now):
        view = status.build(conn, now, _sample(now - 12 * S), None, None)
        assert not view.current.fresh
        assert "最后一次采样在 12秒 前" in status.render(view)

    def test_fresh_engaged_sample(self, conn, now, world):
        view = status.build(conn, now, _sample(now - S, pid=world["a"]), None, None)
        text = status.render(view)
        assert view.current.fresh
        assert f"前台程序：{WT}" in text and "窗口标题：\u2733 Fix login" in text
        assert "识别结果：投入 · 项目 Alpha · 会话 Fix login · 匹配级别 session" in text
        assert "闲置 3 秒（闲置阈值 300 秒）· 监测中" in text

    def test_outside_and_idle(self, conn, now):
        out = status.render(status.build(conn, now, _sample(now, app="chrome.exe", kind="outside", sid=None,
                                                             level=None), None, None))
        assert "识别结果：范围外（不计入投入）" in out and "窗口标题：（不记录）" in out
        idle = status.render(status.build(conn, now, _sample(now, kind="idle", sid=None, level=None,
                                                              idle=40, threshold=30), None, None))
        assert "识别结果：闲置" in idle and "闲置 40 秒（闲置阈值 30 秒）" in idle

    def test_app_level_engaged_is_unattributed(self, conn, now):
        text = status.render(status.build(conn, now, _sample(now, sid=None, level="app"), None, None))
        assert "识别结果：投入 · 未归类 · 匹配级别 app" in text

    def test_paused(self, conn, now):
        snap = live.sample_snapshot(now, None, None, True, 300)
        text = status.render(status.build(conn, now, snap, None, None))
        assert "监测已暂停" in text


# ---------------------------------------------------------------- segments

def test_recent_segments_only_last_30_minutes(conn, now, world):
    _seg(conn, now - 40 * MIN, 5 * MIN, world["a"], "s-alpha-1")
    _seg(conn, now - 20 * MIN, 5 * MIN, world["a"], "s-alpha-1")
    _seg(conn, now - 15 * MIN, 2 * MIN, None, None, kind="idle", level=None)
    _seg(conn, now - 10 * MIN, 3 * MIN, world["b"], None, level="project")
    view = status.build(conn, now, None, None, None)
    assert [r.kind for r in view.segments] == ["engaged", "idle", "engaged"]
    text = status.render(view)
    start = status.fmt_clock(now - 20 * MIN)
    end = status.fmt_clock(now - 15 * MIN)
    assert f"{start}–{end}  投入  Alpha / Fix login  [session]" in text
    assert "闲置" in text and "Beta  [project]" in text
    assert status.fmt_clock(now - 40 * MIN) + "–" not in text


def test_many_segments_are_capped(conn, now, world):
    for i in range(status.SEGMENT_LIMIT + 5):
        _seg(conn, now - 29 * MIN + i * 10 * S, 10 * S, world["a"], "s-alpha-1")
    view = status.build(conn, now, None, None, None)
    assert len(view.segments) == status.SEGMENT_LIMIT and view.segments_hidden == 5
    assert "更早的 5 个未显示" in status.render(view)


# ---------------------------------------------------------------- switches

def test_switch_counts_and_last_ten(conn, now, day0, world):
    a, b = world["a"], world["b"]
    t = day0 + H
    # a1 -> a2 (same) then alternate a1 / b1 eleven times (cross)
    _seg(conn, t, MIN, a, "s-alpha-1")
    _seg(conn, t + MIN, MIN, a, "s-alpha-2")
    for i in range(11):
        pid, sid = (b, "s-beta-1") if i % 2 == 0 else (a, "s-alpha-1")
        _seg(conn, t + (2 + i) * MIN, MIN, pid, sid)
    view = status.build(conn, now, None, None, None)
    assert (view.cross_switches, view.same_switches) == (11, 1)
    assert len(view.switches) == status.SWITCH_LIMIT
    assert view.switches[-1].at == t + 12 * MIN
    text = status.render(view)
    assert "【今日切换】跨项目 11 次，同项目 1 次" in text
    assert f"{status.fmt_clock(t + 12 * MIN)}  跨项目  Alpha / Fix login → Beta / Write docs" in text


def test_same_project_switch_listed(conn, now, day0, world):
    _seg(conn, day0 + H, MIN, world["a"], "s-alpha-1")
    _seg(conn, day0 + H + MIN, MIN, world["a"], "s-alpha-2")
    text = status.render(status.build(conn, now, None, None, None))
    assert "同项目  Alpha / Fix login → Alpha / s-alpha-" in text


def test_no_switches_yet(conn, now):
    assert "今天还没有切换" in status.render(status.build(conn, now, None, None, None))


# ---------------------------------------------------------------- waits

def test_waits_with_destinations(conn, now, day0, world):
    a, b = world["a"], world["b"]
    t = day0 + H
    _seg(conn, t, 2 * MIN, a, "s-alpha-1")
    _seg(conn, t + 2 * MIN, 3 * MIN, b, "s-beta-1")
    _turn(conn, "s-alpha-1", t + MIN, 130 * S)        # went to Beta
    _turn(conn, "s-alpha-1", t + 10 * MIN, 20 * S)    # too short
    _turn(conn, "s-alpha-1", now - 65 * S, None)      # still running
    _seg(conn, now - 2 * MIN, 2 * MIN, a, "s-alpha-1")
    view = status.build(conn, now, None, None, None)
    assert [w.state for w in view.waits] == ["done", "short", "running"]
    assert view.waits[0].destination == "existing" and view.waits[2].destination == "same"
    text = status.render(view)
    assert "【今日等待期】共 3 次（计入去向 1 次）" in text
    assert f"{status.fmt_clock(t + MIN)}  等了 2分10秒  Alpha / Fix login → 切到已有项目" in text
    assert "等了 20秒  Alpha / Fix login → 短于 30 秒，不计入" in text
    assert "进行中，已 1分5秒  Alpha / Fix login → 目前：留在同项目" in text


def test_wait_to_new_project_names_it(conn, now, day0, world):
    new = store.create_project(conn, "Fresh", "discovered", "c:\\fresh").id
    with conn:
        conn.execute("update projects set first_seen_at = ? where id = ?", (day0 + H, new))
    _seg(conn, day0 + H, 3 * MIN, new, None, level="project")
    _turn(conn, "s-alpha-1", day0 + H, 2 * MIN)
    text = status.render(status.build(conn, now, None, None, None))
    assert "→ 开了新项目 Fresh" in text


def test_wait_with_nothing_in_front_is_idle(conn, now, day0, world):
    _turn(conn, "s-alpha-1", day0 + H, 2 * MIN)
    assert "→ 闲置或离开" in status.render(status.build(conn, now, None, None, None))


def test_many_waits_are_capped(conn, now, day0, world):
    for i in range(status.WAIT_LIMIT + 3):
        _turn(conn, "s-alpha-1", day0 + H + i * MIN, 40 * S)
    view = status.build(conn, now, None, None, None)
    assert len(view.waits) == status.WAIT_LIMIT and view.waits_hidden == 3
    assert view.waits_total == status.WAIT_LIMIT + 3
    assert "更早的 3 次未显示" in status.render(view)


def test_no_waits_today(conn, now):
    assert "今天还没有等待期" in status.render(status.build(conn, now, None, None, None))


# ---------------------------------------------------------------- collectors

def test_collector_health(conn, now):
    st = live.CollectorStats(started_at=now - H)
    st.record(now - 10 * S, PollResult(3, 0, 1, 0, 0))
    st.record(now - 5 * S, PollResult(0, 0, 0, 0, 0))
    view = status.build(conn, now, None, st.snapshot(now - 5 * S, False), now - 12 * S)
    text = status.render(view)
    c = status.fmt_clock
    assert (f"Claude hook 收件箱：最后读取 {c(now - 5 * S)} · 最后读到新事件 {c(now - 10 * S)} · "
            f"本次运行共 3 条 · 收件箱文件更新于 {c(now - 12 * S)}") in text
    assert "Claude transcript：最后读取" in text and "最后读到新事件 无" in text
    assert "Codex rollout：" in text and "本次运行共 1 条" in text


def test_collector_missing_or_paused(conn, now):
    assert "还没有采集记录" in status.render(status.build(conn, now, None, None, None))
    snap = live.CollectorStats(started_at=now).snapshot(now, True)
    text = status.render(status.build(conn, now, None, snap, None))
    assert "采集已暂停" in text and "收件箱文件还不存在" in text


# ---------------------------------------------------------------- reading live files

def test_current_text_reads_live_files(conn, now, world):
    live.publish_sample(_sample(now, pid=world["a"]))
    paths_inbox = status.inbox_mtime_ms()
    assert paths_inbox is None
    text = status.current_text(conn, now)
    assert "项目 Alpha" in text and text.startswith("实时状态 · ")
