"""Active lines and the one remaining 只发不看 signal (轮流发不看), as pure functions over facts.

秒回 and 消息变短 were dropped from M1: judging "是否敷衍" is out of scope now, the product
only tracks whether a conversation is running and whether attention is scattered across too
many / switched too often. Nothing here touches the database or the clock: `now` and every
fact are passed in, so each scenario is a plain unit test.
"""
from __future__ import annotations

from dataclasses import dataclass

from attn.rules.config import RulesConfig


@dataclass(frozen=True)
class Msg:
    id: int
    session_id: str
    ts: int
    chars: int
    text: str | None


@dataclass(frozen=True)
class Turn:
    session_id: str
    started_at: int
    ended_at: int | None
    end_reason: str | None
    output_chars: int | None
    wait_at: int | None = None       # stopped to ask the user (permission prompt); kept for M3
    resumed_at: int | None = None    # went on working after that


@dataclass(frozen=True)
class Seg:
    started_at: int
    ended_at: int
    session_id: str | None


@dataclass(frozen=True)
class Line:
    session_id: str
    running: bool          # 执行中：an agent turn is open. The only state M1/M2 show.
    unread: bool           # the last answer has not been read (see unread_sessions); kept for M3
    last_activity: int


@dataclass(frozen=True)
class RoundRobin:
    active: bool
    unread_replies: int
    sessions: tuple[str, ...]
    last_msg_id: int | None


# ---------------------------------------------------------------- helpers

def expected_read_ms(chars: int, cfg: RulesConfig) -> int:
    return int(chars / cfg.read_chars_per_s * 1000)


def dwell_ms(segs: list[Seg], session_id: str, start: int, end: int) -> int:
    """Time the user's foreground was on `session_id` within [start, end)."""
    total = 0
    for s in segs:
        if s.session_id != session_id:
            continue
        lo, hi = max(s.started_at, start), min(s.ended_at, end)
        if hi > lo:
            total += hi - lo
    return total


def answered_turn(turns: list[Turn], session_id: str, before: int) -> Turn | None:
    """The latest turn of the session that the agent finished (not cut by the next prompt)
    with a known output length, ending at or before `before`."""
    best = None
    for t in turns:
        if (t.session_id == session_id and t.end_reason == "complete" and t.ended_at is not None
                and t.ended_at <= before and t.output_chars):
            if best is None or t.ended_at > best.ended_at:
                best = t
    return best


# ---------------------------------------------------------------- active lines

def active_lines(msgs: list[Msg], turns: list[Turn], segs: list[Seg], now: int,
                 cfg: RulesConfig) -> list[Line]:
    """Sessions with a user message in the active window or an agent turn still running."""
    since = now - cfg.active_window_s * 1000
    last: dict[str, int] = {}
    for m in msgs:
        if since <= m.ts <= now:
            last[m.session_id] = max(last.get(m.session_id, 0), m.ts)
    running = {t.session_id for t in turns if t.ended_at is None and t.started_at <= now}
    for t in turns:
        if t.session_id in running:
            last[t.session_id] = max(last.get(t.session_id, 0), t.started_at)
    unread = set(unread_sessions(msgs, turns, segs, now, cfg, set(last)))
    lines = [Line(sid, sid in running, sid in unread, ts) for sid, ts in last.items()]
    return sorted(lines, key=lambda x: -x.last_activity)


def unread_sessions(msgs: list[Msg], turns: list[Turn], segs: list[Seg], now: int,
                    cfg: RulesConfig, among: set[str]) -> list[str]:
    """Sessions whose last finished answer got no reply yet and too little foreground time."""
    out = []
    for sid in among:
        t = answered_turn(turns, sid, now)
        if t is None:
            continue
        if any(m.session_id == sid and m.ts >= t.ended_at for m in msgs):
            continue  # replied since: handled by round robin
        if any(x.session_id == sid and x.ended_at is None for x in turns):
            continue  # working again
        need = expected_read_ms(t.output_chars or 0, cfg) * cfg.rr_dwell_ratio
        if dwell_ms(segs, sid, t.ended_at, now) < need:
            out.append(sid)
    return sorted(out)


# ---------------------------------------------------------------- 轮流发不看

def round_robin(msgs: list[Msg], turns: list[Turn], segs: list[Seg], now: int,
                cfg: RulesConfig) -> RoundRobin:
    """Replies sent while hopping between sessions, each without reading that session's answer.

    A reply counts when the previous message went to another session and the time spent
    on this session since its last answer is below the reading time × rr_dwell_ratio.
    """
    since = now - cfg.rr_window_s * 1000
    recent = sorted((m for m in msgs if since <= m.ts <= now), key=lambda m: m.ts)
    hits: list[Msg] = []
    prev_sid = None
    for m in recent:
        hopped = prev_sid is not None and prev_sid != m.session_id
        prev_sid = m.session_id
        if not hopped:
            continue
        t = answered_turn(turns, m.session_id, m.ts)
        if t is None:
            continue
        need = expected_read_ms(t.output_chars or 0, cfg) * cfg.rr_dwell_ratio
        if dwell_ms(segs, m.session_id, t.ended_at, m.ts) < need:
            hits.append(m)
    sessions = tuple(sorted({m.session_id for m in hits}))
    active = len(hits) >= cfg.rr_min_unread and len(sessions) >= cfg.rr_min_sessions
    return RoundRobin(active, len(hits), sessions, hits[-1].id if hits else None)


# ---------------------------------------------------------------- colour

def capsule_color(lines: int, rr_active: bool, cfg: RulesConfig) -> str:
    """normal | scattered (偏散) | overload (过载). One line alone is never a problem."""
    if lines <= 1:
        return "normal"
    if rr_active or lines >= cfg.lines_overload:
        return "overload"
    if lines >= cfg.lines_scattered:
        return "scattered"
    return "normal"
