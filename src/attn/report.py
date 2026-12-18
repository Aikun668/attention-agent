"""Daily review text (PRD 第 5、6 节). Facts and numbers only: no scores, no advice.

render() is pure: it turns DayMetrics plus a {project id: name} map into text.
day_report() loads one day from SQLite and renders it.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime

from attn import metrics
from attn.metrics import DayMetrics

MIN_MS = 60_000
HOUR_MS = 3_600_000
INDENT = "  "
DAY_PERIOD = "今天"
WINDOW_PERIOD = "这段时间"
MAX_SPAN_MS = 24 * HOUR_MS
_SPAN = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?")


def fmt_duration(ms: int) -> str:
    """Whole minutes, rounded: 0分, 1分, 1小时1分, 2小时."""
    minutes = round(ms / MIN_MS)
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest}分"
    return f"{hours}小时{rest}分" if rest else f"{hours}小时"


def _pct(part: int, whole: int) -> int:
    return round(part * 100 / whole) if whole else 0


def _name(pid: int | None, names: dict[int, str]) -> str:
    if pid is None:
        return "未归类"
    return names.get(pid) or f"项目#{pid}"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return "、".join(items[:-1]) + " 和 " + items[-1]


def _headline(m: DayMetrics, names: dict[int, str], period: str = DAY_PERIOD) -> list[str]:
    main = None
    if not m.intent_declared:
        text = "今天未声明主线。"
    elif m.main_project_id is None:
        text = "今天声明的主线项目已删除。"
    else:
        main = _name(m.main_project_id, names)
        text = f"今天主线是 {main}。"
    if m.intent_declared and m.side_project_id is not None:
        text += f"副线是 {_name(m.side_project_id, names)}。"
    if not m.engaged_ms_total:
        return [text + f"{period}没有记录到投入时间。"]
    spent = (f"{m.engaged_ms_total / HOUR_MS:.1f} 小时" if period == DAY_PERIOD
             else fmt_duration(m.engaged_ms_total))
    text += f"你在 {m.projects_touched} 个项目上花了 {spent}"
    if m.engaged_ms_unattributed:
        text += f"（其中未归类 {fmt_duration(m.engaged_ms_unattributed)}）"
    if main is not None and m.main_share is not None:
        text += f"，{main} 占 {round(m.main_share * 100)}%"
    text += "。"
    text += f"跨项目切换 {m.cross_switches} 次，同项目切换 {m.same_switches} 次。"
    if main is not None and m.longest_main_run_ms is not None:
        text += f"在 {main} 上最长连续待了 {round(m.longest_main_run_ms / MIN_MS)} 分钟。"
    return [text]


def _breakdown(m: DayMetrics, names: dict[int, str]) -> list[str]:
    if not m.engaged_ms_total:
        return []
    rows = sorted(m.engaged_ms_by_project.items(), key=lambda kv: (-kv[1], kv[0]))
    lines = ["各项目投入："]
    lines += [f"{INDENT}{_name(pid, names)}  {fmt_duration(ms)}（{_pct(ms, m.engaged_ms_total)}%）"
              for pid, ms in rows]
    if m.engaged_ms_unattributed:
        lines.append(f"{INDENT}未归类 {fmt_duration(m.engaged_ms_unattributed)}"
                     f"（{_pct(m.engaged_ms_unattributed, m.engaged_ms_total)}%）")
    return lines


def _waits(m: DayMetrics, names: dict[int, str]) -> list[str]:
    if not m.waits_counted:
        return ["没有超过 30 秒的等待。"]
    d = m.wait_destinations
    same, existing, new, idle = (d.get(k, 0) for k in ("same", "existing", "new", "idle"))
    away = existing + new
    text = f"超过 30 秒的等待共 {m.waits_counted} 次。等 Agent 的时候有 {away} 次切去了别的项目"
    if new:
        new_names = _join([_name(pid, names) for pid in m.wait_new_projects])
        text += f"，其中 {new} 次开了新项目 {new_names}" if new_names else f"，其中 {new} 次开了新项目"
    text += "。"
    detail = (f"等待去向：留在同项目 {same} 次，切到已有项目 {existing} 次，"
              f"开了新项目 {new} 次，闲置或离开 {idle} 次。")
    return [text, detail]


def _new_projects(m: DayMetrics, names: dict[int, str], period: str = DAY_PERIOD) -> list[str]:
    if not m.new_projects:
        return []
    listed = "、".join(_name(pid, names) for pid in m.new_projects)
    return [f"{period}新开了 {len(m.new_projects)} 个项目：{listed}。"]


def render(m: DayMetrics, names: dict[int, str], title: str | None = None,
           period: str = DAY_PERIOD) -> str:
    title = title or f"{m.day.month}月{m.day.day}日复盘"
    lines = [title, *_headline(m, names, period), *_breakdown(m, names), *_waits(m, names),
             *_new_projects(m, names, period)]
    return "\n".join(lines) + "\n"


def day_report(conn: sqlite3.Connection, day: date) -> str:
    facts = metrics.load_facts(conn, day)
    names = {pid: p.name for pid, p in facts.projects.items()}
    return render(metrics.compute(facts), names)


# ---------------------------------------------------------------- time windows

def parse_span(text: str) -> int:
    """"30m" / "2h" / "1h30m" -> milliseconds (1 minute to 24 hours)."""
    t = (text or "").strip().lower()
    m = _SPAN.fullmatch(t)
    if not t or m is None:
        raise ValueError(f"时长格式应为 30m、2h 或 1h30m：{text}")
    ms = int(m[1] or 0) * HOUR_MS + int(m[2] or 0) * MIN_MS
    if not 0 < ms <= MAX_SPAN_MS:
        raise ValueError(f"时长应在 1 分钟到 24 小时之间：{text}")
    return ms


def span_label(ms: int) -> str:
    hours, minutes = divmod(ms // MIN_MS, 60)
    parts = ([f"{hours} 小时"] if hours else []) + ([f"{minutes} 分钟"] if minutes or not hours else [])
    return " ".join(parts)


def _clock(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000).strftime("%H:%M")


def recent_report(conn: sqlite3.Connection, now: int, span_ms: int) -> str:
    """The daily review rules applied to the last `span_ms` only (fast iteration)."""
    start = now - span_ms
    facts = metrics.load_window(conn, start, now)
    names = {pid: p.name for pid, p in facts.projects.items()}
    title = f"最近 {span_label(span_ms)}复盘（{_clock(start)}–{_clock(now)}）"
    return render(metrics.compute(facts), names, title=title, period=WINDOW_PERIOD)
