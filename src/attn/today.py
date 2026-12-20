"""On-demand island charts. Intervals are half-open, in UTC milliseconds."""
from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from attn import ingest
from attn.rules.pa import WINDOW_MS
from attn.rules.signals import Seg

STEP = 15 * 60_000
# Beijing civil time is UTC+08:00 year-round for current activity.
BEIJING = timezone(timedelta(hours=8))


def _visits(conn: sqlite3.Connection, day: int, now: int, current: Seg | None):
    # The current visit may already have a shorter, checkpointed copy.
    spans = {(r[0], r[2]): r[1] for r in conn.execute(
        "SELECT started_at, ended_at, session_id FROM focus_segments "
        "WHERE kind='engaged' AND match_level='session' AND session_id IS NOT NULL "
        "AND started_at < ? AND ended_at > ? ORDER BY id", (now, day))}
    if current and current.session_id:
        key = current.started_at, current.session_id
        spans[key] = max(spans.get(key, 0), current.ended_at)
    return sorted((max(a, day), min(b, now), sid) for (a, sid), b in spans.items()
                  if max(a, day) < min(b, now))


def _target_state(conn: sqlite3.Connection, sid: str, at: int) -> str:
    # Look up the turn at entry, even if its answer was produced yesterday.
    row = conn.execute(
        "SELECT started_at, ended_at, end_reason FROM agent_turns "
        "WHERE session_id=? AND started_at<=? ORDER BY started_at DESC, id DESC LIMIT 1",
        (sid, at)).fetchone()
    if row:
        start, end, reason = row
        if at < start + ingest.MAX_TURN_MS and (end is None or at < end):
            return "running"
        if end is not None and end <= at and reason == "complete":
            return "complete"
    return "other"


def _events(conn: sqlite3.Connection, day: int, now: int):
    events = []
    for sid, start, end in conn.execute(
            "SELECT session_id, started_at, ended_at FROM agent_turns "
            "WHERE started_at >= ? AND started_at < ? AND (ended_at IS NULL OR ended_at > ?)",
            (day - ingest.MAX_TURN_MS, now, day)):
        stop = min(end if end is not None else now, now, start + ingest.MAX_TURN_MS)
        begin = max(start, day)
        if begin < stop:
            events.extend([(begin, 1, sid), (stop, -1, sid)])
    return sorted(events)


def _period(visits: list[list[int]], start: int, end: int) -> dict:
    """Rank by dwell within the window, locate a single uninterrupted stay."""
    totals: Counter[int] = Counter()
    longest = None
    best = 0
    for a, b, label in visits:
        left, right = max(a, start), min(b, end)
        if left >= right:
            continue
        totals[label] += right - left
        if right - left > best:
            best = right - left
            longest = [left, right, label]
    return dict(start=start, end=end, order=[i for i, _ in totals.most_common()], longest=longest)


def summary(conn: sqlite3.Connection, now: int, current: Seg | None = None) -> dict:
    date = datetime.fromtimestamp(now / 1000, BEIJING).date()
    day = int(datetime.combine(date, time.min, BEIJING).timestamp() * 1000)
    noon = int(datetime.combine(date, time(12), BEIJING).timestamp() * 1000)
    visits = _visits(conn, day, now, current)
    events = _events(conn, day, now)
    first = min(visits[0][0] if visits else now, events[0][0] if events else now)
    start = day + (first - day) // STEP * STEP if first < now else now
    bins = [dict(peak=0, running=0, complete=0, other=0) for _ in range(start, now, STEP)]

    # Count distinct active conversations over each nonempty time span. Jobs
    # that touched the same quarter hour need not ever have run together.
    active: Counter[str] = Counter()
    prev = start
    for t, delta, sid in events:
        if prev < t and active:
            for i in range((prev-start) // STEP, (t-1-start) // STEP + 1):
                bins[i]["peak"] = max(bins[i]["peak"], len(active))
        active[sid] += delta
        if not active[sid]:
            del active[sid]
        prev = t

    totals: Counter[str] = Counter()
    previous = None
    for a, b, sid in visits:
        totals[sid] += b - a
        # No invented transition after a long absence or a same-chat return.
        if previous and sid != previous[0] and a - previous[1] < WINDOW_MS:
            bins[(a-start) // STEP][_target_state(conn, sid, a)] += 1
        previous = sid, b

    # Send only display names and indexed intervals, not messages or paths.
    # Color slots follow first appearance, not a changing dwell ranking or
    # title. Keep the original label ordering for older island clients.
    first_seen = {sid: i for i, sid in enumerate(totals)}
    labels, slots, index = [], [], {}
    for sid, _ in totals.most_common():
        row = conn.execute("SELECT title FROM sessions WHERE id=?", (sid,)).fetchone()
        index[sid] = len(labels)
        labels.append(row[0] if row and row[0] else sid[:8])
        slots.append(first_seen[sid])
    spans = [[a, b, index[sid]] for a, b, sid in visits]
    split = min(now, max(start, noon))
    periods = dict(all=_period(spans, start, now), am=_period(spans, start, split),
                   pm=_period(spans, split, now))
    return dict(day=day, start=start, end=now, step=STEP, labels=labels, bins=bins,
                slots=slots, visits=spans, periods=periods)
