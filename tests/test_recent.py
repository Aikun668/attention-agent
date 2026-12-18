"""Replay over a time window: attn report --since, 最近 30 分钟复盘."""
from __future__ import annotations

from datetime import date

import pytest

from attn import metrics, report, store

DAY = date(2026, 12, 14)
MIN = 60_000
H = 3600_000


def _proj(conn, name: str, source: str = "imported", first_seen: int | None = None) -> int:
    pid = store.create_project(conn, name, source, f"c:\\{name}").id
    if first_seen is not None:
        with conn:
            conn.execute("update projects set first_seen_at = ? where id = ?", (first_seen, pid))
    return pid


def _session(conn, sid: str, pid: int | None, ts: int = 0) -> None:
    with conn:
        conn.execute("insert into sessions (id, tool, project_id, started_at, last_seen_at) "
                     "values (?, 'claude', ?, ?, ?)", (sid, pid, ts, ts))


def _seg(conn, start: int, minutes: float, pid: int | None, sid: str | None = None,
         kind: str = "engaged") -> None:
    with conn:
        conn.execute("insert into focus_segments (started_at, ended_at, kind, app, session_id, project_id, "
                     "match_level) values (?, ?, ?, 'WindowsTerminal.exe', ?, ?, 'session')",
                     (start, start + int(minutes * MIN), kind, sid, pid))


def _turn(conn, sid: str, start: int, minutes: float | None) -> None:
    end = None if minutes is None else start + int(minutes * MIN)
    with conn:
        conn.execute("insert into agent_turns (session_id, started_at, ended_at) values (?, ?, ?)",
                     (sid, start, end))


@pytest.fixture
def day0() -> int:
    return store.day_bounds(DAY)[0]


class TestParseSpan:
    @pytest.mark.parametrize("text,ms", [("30m", 30 * MIN), ("2h", 2 * H), ("1h30m", 90 * MIN),
                                         ("90M", 90 * MIN), (" 1m ", MIN), ("24h", 24 * H)])
    def test_ok(self, text, ms):
        assert report.parse_span(text) == ms

    @pytest.mark.parametrize("bad", ["", "30", "m", "0m", "25h", "1d", "-5m", "30s", "h30"])
    def test_bad(self, bad):
        with pytest.raises(ValueError):
            report.parse_span(bad)

    @pytest.mark.parametrize("ms,label", [(30 * MIN, "30 分钟"), (2 * H, "2 小时"),
                                          (90 * MIN, "1 小时 30 分钟")])
    def test_label(self, ms, label):
        assert report.span_label(ms) == label


@pytest.fixture
def scene(conn, day0):
    a, b = _proj(conn, "A"), _proj(conn, "B")
    _session(conn, "s1", a)
    _session(conn, "s2", b)
    now = day0 + 2 * H + 20 * MIN
    _seg(conn, day0 + H, 10, a, "s1")                      # before the window: ignored
    _seg(conn, day0 + H + 40 * MIN, 20, a, "s1")           # 1:40-2:00, window starts 1:50
    _seg(conn, day0 + 2 * H, 10, b, "s2")
    _seg(conn, day0 + 2 * H + 10 * MIN, 10, a, "s1")
    _turn(conn, "s1", day0 + H, 5)                         # before the window, stayed on A
    _turn(conn, "s1", day0 + 2 * H - 2 * MIN, 5)          # 1:58-2:03, went to B
    return {"a": a, "b": b, "now": now, "start": now - 30 * MIN}


class TestWindowMetrics:
    def test_time_and_switches_only_inside(self, conn, scene):
        m = metrics.compute(metrics.load_window(conn, scene["start"], scene["now"]))
        assert m.engaged_ms_total == 30 * MIN
        assert m.engaged_ms_by_project == {scene["a"]: 20 * MIN, scene["b"]: 10 * MIN}
        assert (m.cross_switches, m.same_switches) == (2, 0)

    def test_waits_only_started_inside(self, conn, scene):
        m = metrics.compute(metrics.load_window(conn, scene["start"], scene["now"]))
        assert m.waits_counted == 1 and m.wait_destinations == {"existing": 1}

    def test_day_metrics_unchanged(self, conn, scene):
        m = metrics.day_metrics(conn, DAY)
        assert m.engaged_ms_total == 50 * MIN
        assert m.waits_counted == 2 and m.wait_destinations == {"same": 1, "existing": 1}

    def test_new_projects_only_if_first_seen_inside(self, conn, day0):
        start, now = day0 + 2 * H, day0 + 2 * H + 30 * MIN
        _proj(conn, "Early", "discovered", first_seen=day0 + H)
        late = _proj(conn, "Late", "discovered", first_seen=day0 + 2 * H + 5 * MIN)
        m = metrics.compute(metrics.load_window(conn, start, now))
        assert m.new_projects == [late]

    def test_window_day_is_the_day_of_its_end(self, conn, day0):
        facts = metrics.load_window(conn, day0 - 10 * MIN, day0 + 20 * MIN)
        assert facts.day == DAY and facts.window == (day0 - 10 * MIN, day0 + 20 * MIN)


class TestRecentReport:
    def test_title_and_numbers(self, conn, scene):
        text = report.recent_report(conn, scene["now"], 30 * MIN)
        first = text.splitlines()[0]
        assert first.startswith("最近 30 分钟复盘（") and first.endswith("）")
        assert "花了 30分" in text and "跨项目切换 2 次" in text
        assert "A  20分" in text and "B  10分" in text

    def test_empty_window(self, conn, day0):
        text = report.recent_report(conn, day0 + 3 * H, 30 * MIN)
        assert "这段时间没有记录到投入时间。" in text and "今天没有" not in text
