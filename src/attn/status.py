"""Live status: what attnd sees right now (托盘「实时状态」窗口, `attn status`).

build() reads the database plus the live snapshots that attnd's threads write
(attn.live) and returns a StatusView; render() turns it into text. The tkinter
window only puts that text on screen once a second.

Sections:
  当前识别          foreground app, short title, matched project/session, match level, idle
  最近 30 分钟片段   focus segments that ended in the last 30 minutes
  今日切换          counts and the last SWITCH_LIMIT switch events (metrics.switch_events)
  今日等待期        every agent turn of the day and where the wait went (metrics.wait_destination);
                    a turn that is still open is shown as 进行中 with its destination so far
  采集器            per source: last poll, last poll that read events, events since attnd started
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime

from attn import live, metrics, paths, store
from attn.metrics import Facts, Switch

STALE_MS = 5_000  # the sampler writes every second
COLLECT_STALE_MS = 15_000  # the collector writes every 5 seconds
RECENT_MS = 30 * 60_000
SEGMENT_LIMIT = 20
SWITCH_LIMIT = 10
WAIT_LIMIT = 15
SESSION_MAX = 24

KIND_LABELS = {"engaged": "投入", "idle": "闲置", "outside": "范围外"}
DEST_LABELS = {"same": "留在同项目", "existing": "切到已有项目", "new": "开了新项目",
               "idle": "闲置或离开"}
SOURCE_LABELS = {"hooks": "Claude hook 收件箱", "transcripts": "Claude transcript",
                 "codex": "Codex rollout", "git": "git 项目变动"}


# ---------------------------------------------------------------- view

@dataclass(frozen=True)
class Current:
    sample: dict | None
    fresh: bool
    age_ms: int | None


@dataclass(frozen=True)
class SegmentRow:
    start: int
    end: int
    kind: str
    app: str | None
    session_id: str | None
    project_id: int | None
    match_level: str | None


@dataclass(frozen=True)
class WaitRow:
    start: int
    end: int | None
    session_id: str
    project_id: int | None
    state: str  # done | short | running
    destination: str | None
    new_project_id: int | None


@dataclass(frozen=True)
class StatusView:
    now: int
    current: Current
    segments: list[SegmentRow]
    segments_hidden: int
    cross_switches: int
    same_switches: int
    switches: list[Switch]
    waits: list[WaitRow]
    waits_total: int
    waits_hidden: int
    collect: dict | None
    inbox_mtime: int | None
    projects: dict[int, str]
    sessions: dict[str, str | None]


# ---------------------------------------------------------------- formatting

def fmt_clock(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000).strftime("%H:%M:%S")


def fmt_elapsed(ms: int) -> str:
    secs = max(0, ms) // 1000
    if secs < 60:
        return f"{secs}秒"
    if secs < 3600:
        m, s = divmod(secs, 60)
        return f"{m}分{s}秒" if s else f"{m}分"
    h, m = divmod(secs // 60, 60)
    return f"{h}小时{m}分" if m else f"{h}小时"


def session_label(session_id: str | None, title: str | None) -> str:
    if title and title.strip():
        t = title.strip()
        return t if len(t) <= SESSION_MAX else t[: SESSION_MAX - 1] + "…"
    return (session_id or "")[:8]


# ---------------------------------------------------------------- build

def _recent_segments(conn: sqlite3.Connection, now: int) -> list[SegmentRow]:
    rows = conn.execute(
        "SELECT started_at, ended_at, kind, app, session_id, project_id, match_level "
        "FROM focus_segments WHERE ended_at > ? ORDER BY started_at, id", (now - RECENT_MS,))
    return [SegmentRow(*tuple(r)) for r in rows]


def _wait_rows(facts: Facts, now: int) -> list[WaitRow]:
    segs = sorted(facts.segments, key=lambda s: s.start)
    out = []
    for t in facts.turns:
        if t.end is None:
            state, probe = "running", replace(t, end=max(now, t.start + 1))
        elif t.end - t.start < metrics.MIN_WAIT_MS:
            state, probe = "short", None
        else:
            state, probe = "done", t
        dest, new_id = metrics.wait_destination(probe, segs, facts) if probe else (None, None)
        out.append(WaitRow(t.start, t.end, t.session_id, t.project_id, state, dest, new_id))
    return out


def _session_titles(conn: sqlite3.Connection, ids: set[str]) -> dict[str, str | None]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT id, title FROM sessions WHERE id IN ({marks})", sorted(ids))
    return {r["id"]: r["title"] for r in rows}


def _current(sample: dict | None, now: int) -> Current:
    if sample is None or not isinstance(sample.get("ts"), int):
        return Current(None, False, None)
    age = now - sample["ts"]
    return Current(sample, age <= STALE_MS, age)


def build(conn: sqlite3.Connection, now: int, sample: dict | None, collect: dict | None,
          inbox_mtime: int | None) -> StatusView:
    day = store.day_of(now)
    start, end = store.day_bounds(day)
    facts = metrics.load_facts(conn, day)
    engaged = [s for s in metrics.clip(facts.segments, start, end) if s.kind == "engaged"]
    switches = metrics.switch_events(engaged)
    cross = sum(e.cross for e in switches)
    segments = _recent_segments(conn, now)
    waits = _wait_rows(facts, now)
    current = _current(sample, now)

    ids = {s.session_id for s in segments if s.session_id}
    ids |= {x.session_id for e in switches[-SWITCH_LIMIT:] for x in (e.before, e.after) if x.session_id}
    ids |= {w.session_id for w in waits[-WAIT_LIMIT:]}
    if current.sample and current.sample.get("session_id"):
        ids.add(current.sample["session_id"])
    return StatusView(
        now=now, current=current,
        segments=segments[-SEGMENT_LIMIT:], segments_hidden=max(0, len(segments) - SEGMENT_LIMIT),
        cross_switches=cross, same_switches=len(switches) - cross, switches=switches[-SWITCH_LIMIT:],
        waits=waits[-WAIT_LIMIT:], waits_total=len(waits), waits_hidden=max(0, len(waits) - WAIT_LIMIT),
        collect=collect, inbox_mtime=inbox_mtime,
        projects={pid: p.name for pid, p in facts.projects.items()},
        sessions=_session_titles(conn, ids))


# ---------------------------------------------------------------- render

def _project(v: StatusView, pid: int | None) -> str:
    if pid is None:
        return "未归类"
    return v.projects.get(pid) or f"项目#{pid}"


def _target(v: StatusView, pid: int | None, sid: str | None) -> str:
    name = _project(v, pid)
    return f"{name} / {session_label(sid, v.sessions.get(sid))}" if sid else name


def _recognized(v: StatusView, s: dict) -> str:
    kind = s.get("kind")
    if kind == "idle":
        return "闲置"
    if kind != "engaged":
        return "范围外（不计入投入）"
    parts = ["投入", f"项目 {_project(v, s['project_id'])}" if s.get("project_id") is not None else "未归类"]
    if s.get("session_id"):
        parts.append(f"会话 {session_label(s['session_id'], v.sessions.get(s['session_id']))}")
    if s.get("match_level"):
        parts.append(f"匹配级别 {s['match_level']}")
    return " · ".join(parts)


def _render_current(v: StatusView) -> list[str]:
    c = v.current
    lines = ["【当前识别】"]
    if c.sample is None:
        return lines + ["  attnd 没有在运行（还没有采样记录）。双击 安装.cmd 或运行 attn setup --yes 启动。"]
    if not c.fresh:
        return lines + [f"  attnd 没有在运行，或采样已停止：最后一次采样在 {fmt_elapsed(c.age_ms or 0)} 前。"]
    s = c.sample
    if s.get("paused"):
        return lines + ["  监测已暂停（托盘菜单「恢复监测」或 attn resume）。"]
    idle = int(s.get("idle_s") or 0)
    threshold = int(s.get("idle_threshold_s") or 0)
    platform = {"codex": "Codex", "claude": "Claude Code"}.get(s.get("tool"))
    app = s.get("app") or "（无）"
    return lines + [f"  前台程序：{platform + ' · ' if platform else ''}{app}",
                    f"  窗口标题：{s.get('title') or '（不记录）'}",
                    f"  识别结果：{_recognized(v, s)}",
                    f"  闲置 {idle} 秒（闲置阈值 {threshold} 秒）· 监测中"]


def _render_segments(v: StatusView) -> list[str]:
    total = len(v.segments) + v.segments_hidden
    lines = [f"【最近 30 分钟片段】共 {total} 个"]
    if not total:
        return lines + ["  没有片段（切换时记录，进行中的片段约每 10 秒写入一次）"]
    if v.segments_hidden:
        lines.append(f"  （更早的 {v.segments_hidden} 个未显示）")
    for r in v.segments:
        parts = [f"{fmt_clock(r.start)}–{fmt_clock(r.end)}", KIND_LABELS.get(r.kind, r.kind)]
        if r.kind == "engaged":
            parts.append(_target(v, r.project_id, r.session_id))
        elif r.kind == "outside" and r.app:
            parts.append(r.app)
        if r.match_level:
            parts.append(f"[{r.match_level}]")
        lines.append("  " + "  ".join(parts))
    return lines


def _render_switches(v: StatusView) -> list[str]:
    lines = [f"【今日切换】跨项目 {v.cross_switches} 次，同项目 {v.same_switches} 次"]
    if not v.switches:
        return lines + ["  今天还没有切换"]
    for e in v.switches:
        kind = "跨项目" if e.cross else "同项目"
        lines.append(f"  {fmt_clock(e.at)}  {kind}  {_target(v, e.before.project_id, e.before.session_id)}"
                     f" → {_target(v, e.after.project_id, e.after.session_id)}")
    return lines


def _destination(v: StatusView, w: WaitRow) -> str:
    label = DEST_LABELS.get(w.destination or "", "")
    if w.destination == "new" and w.new_project_id is not None:
        label += f" {_project(v, w.new_project_id)}"
    return label


def _render_waits(v: StatusView) -> list[str]:
    counted = sum(w.state == "done" for w in v.waits)
    lines = [f"【今日等待期】共 {v.waits_total} 次（计入去向 {counted} 次）"]
    if not v.waits_total:
        return lines + ["  今天还没有等待期"]
    if v.waits_hidden:
        lines.append(f"  （更早的 {v.waits_hidden} 次未显示）")
    for w in v.waits:
        who = _target(v, w.project_id, w.session_id)
        if w.state == "running":
            lines.append(f"  {fmt_clock(w.start)}  进行中，已 {fmt_elapsed(v.now - w.start)}  {who}"
                         f" → 目前：{_destination(v, w)}")
        elif w.state == "short":
            lines.append(f"  {fmt_clock(w.start)}  等了 {fmt_elapsed((w.end or w.start) - w.start)}  {who}"
                         f" → 短于 30 秒，不计入")
        else:
            lines.append(f"  {fmt_clock(w.start)}  等了 {fmt_elapsed((w.end or w.start) - w.start)}  {who}"
                         f" → {_destination(v, w)}")
    return lines


def _clock_or_none(ts: object) -> str:
    return fmt_clock(ts) if isinstance(ts, int) else "无"


def _render_collect(v: StatusView) -> list[str]:
    inbox = (f"收件箱文件更新于 {fmt_clock(v.inbox_mtime)}" if v.inbox_mtime is not None
             else "收件箱文件还不存在（hook 还没触发过，或没装 hook）")
    lines = ["【采集器】"]
    c = v.collect
    if c is None:
        return lines + ["  还没有采集记录（attnd 启动后每 5 秒采集一次）", f"  {inbox}"]
    if c.get("paused"):
        lines.append("  采集已暂停")
    ts = c.get("ts")
    if isinstance(ts, int) and v.now - ts > COLLECT_STALE_MS:
        lines.append(f"  注意：采集记录停在 {fmt_elapsed(v.now - ts)} 前，attnd 可能没有在运行")
    sources = c.get("sources") or {}
    for name in live.SOURCES:
        s = sources.get(name) or {}
        row = (f"  {SOURCE_LABELS[name]}：最后读取 {_clock_or_none(s.get('last_poll_at'))} · "
               f"最后读到新事件 {_clock_or_none(s.get('last_event_at'))} · 本次运行共 {s.get('events', 0)} 条")
        lines.append(row + (f" · {inbox}" if name == "hooks" else ""))
    return lines


def render(v: StatusView) -> str:
    lines = [f"实时状态 · {fmt_clock(v.now)}", *_render_current(v), "", *_render_segments(v), "",
             *_render_switches(v), "", *_render_waits(v), "", *_render_collect(v)]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- live files

def inbox_mtime_ms() -> int | None:
    try:
        return int(paths.claude_inbox().stat().st_mtime * 1000)
    except OSError:
        return None


def current_text(conn: sqlite3.Connection, now: int | None = None) -> str:
    """Status text from the live snapshot files and the database."""
    now = store.now_ms() if now is None else now
    return render(build(conn, now, live.read_sample(), live.read_collect(), inbox_mtime_ms()))

