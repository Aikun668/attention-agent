"""Daily metrics (PRD 第 5 节, 技术方案 6.2 / 6.4 / 6.5). Pure functions over facts.

load_facts() reads one day from SQLite; compute() never touches the database, so
every rule can be tested with hand-built facts.

Facts.segments may extend past the day end (up to MAX_TURN_MS): time and switches
are computed on segments clipped to the day, wait destinations on the unclipped
ones, so a wait that starts at 04:50 still sees where the user went after 05:00.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from attn import store
from attn.ingest import MAX_TURN_MS

MIN_WAIT_MS = 30_000
# Implementation rule (not in 技术方案, listed in the milestone report): non-main
# time (outside segments plus gaps without records) adding up to less than this
# does not break a continuous main-line run.
RUN_BREAK_OUTSIDE_MS = 5 * 60_000


@dataclass(frozen=True)
class SegmentFact:
    start: int
    end: int
    kind: str  # engaged | idle | outside
    session_id: str | None
    project_id: int | None


@dataclass(frozen=True)
class TurnFact:
    session_id: str
    project_id: int | None
    start: int
    end: int | None


@dataclass(frozen=True)
class ProjectFact:
    id: int
    name: str
    kind: str
    source: str
    first_seen_at: int


@dataclass(frozen=True)
class Intent:
    main_project_id: int | None
    side_project_id: int | None
    skipped: bool


@dataclass(frozen=True)
class Facts:
    day: date
    segments: list[SegmentFact]
    turns: list[TurnFact]
    projects: dict[int, ProjectFact]
    intent: Intent | None
    window: tuple[int, int] | None = None  # [start, end) instead of the whole day


@dataclass(frozen=True)
class DayMetrics:
    day: date
    engaged_ms_total: int
    engaged_ms_by_project: dict[int, int]
    engaged_ms_unattributed: int
    projects_touched: int
    intent_declared: bool
    main_project_id: int | None
    side_project_id: int | None
    main_share: float | None
    new_projects: list[int]
    cross_switches: int
    same_switches: int
    longest_main_run_ms: int | None
    waits_counted: int
    wait_destinations: dict[str, int] = field(default_factory=dict)
    wait_new_projects: list[int] = field(default_factory=list)


# ---------------------------------------------------------------- loading

def load_facts(conn: sqlite3.Connection, day: date) -> Facts:
    start, end = store.day_bounds(day)
    return _load(conn, day, start, end, None)


def load_window(conn: sqlite3.Connection, start: int, end: int) -> Facts:
    """Facts for [start, end) (attn report --since). The day, which gives the main-line
    declaration and the "new project" rule, is the one `end` falls in."""
    if end <= start:
        raise ValueError("window end must be after its start")
    return _load(conn, store.day_of(end - 1), start, end, (start, end))


def _load(conn: sqlite3.Connection, day: date, start: int, end: int,
          window: tuple[int, int] | None) -> Facts:
    segs = [SegmentFact(r["started_at"], r["ended_at"], r["kind"], r["session_id"], r["project_id"])
            for r in conn.execute(
                "SELECT started_at, ended_at, kind, session_id, project_id FROM focus_segments "
                "WHERE ended_at > ? AND started_at < ? ORDER BY started_at",
                (start, end + MAX_TURN_MS))]
    turns = [TurnFact(r["session_id"], r["project_id"], r["started_at"], r["ended_at"])
             for r in conn.execute(
                 "SELECT t.session_id, s.project_id, t.started_at, t.ended_at FROM agent_turns t "
                 "JOIN sessions s ON s.id = t.session_id WHERE t.started_at >= ? AND t.started_at < ? "
                 "ORDER BY t.started_at", (start, end))]
    projects = {r["id"]: ProjectFact(r["id"], r["name"], r["kind"], r["source"], r["first_seen_at"])
                for r in conn.execute("SELECT id, name, kind, source, first_seen_at FROM projects")}
    row = conn.execute("SELECT main_project_id, side_project_id, skipped FROM daily_intent "
                       "WHERE day = ?", (day.isoformat(),)).fetchone()
    intent = Intent(row["main_project_id"], row["side_project_id"], bool(row["skipped"])) if row else None
    return Facts(day, segs, turns, projects, intent, window)


# ---------------------------------------------------------------- compute

def clip(segments: list[SegmentFact], start: int, end: int) -> list[SegmentFact]:
    out = []
    for s in sorted(segments, key=lambda x: x.start):
        a, b = max(s.start, start), min(s.end, end)
        if b > a:
            out.append(SegmentFact(a, b, s.kind, s.session_id, s.project_id))
    return out


def is_new_project(p: ProjectFact, day: date) -> bool:
    """技术方案 6.5: first seen that day, not imported, not the scratch project."""
    return p.kind != "scratch" and p.source != "imported" and store.day_of(p.first_seen_at) == day


@dataclass(frozen=True)
class Switch:
    at: int  # start of the segment switched to
    cross: bool  # True: cross-project, False: same project, other session
    before: SegmentFact
    after: SegmentFact


def switch_events(engaged: list[SegmentFact]) -> list[Switch]:
    """技术方案 6.2: adjacent engaged segments with different sessions are a switch;
    cross-project if the projects differ too. A project-level segment (no session)
    next to a session in the same project also counts as a same-project switch.
    App-level segments (no project, no session) are transparent, like idle/outside."""
    known = [s for s in engaged if s.project_id is not None or s.session_id is not None]
    out: list[Switch] = []
    for prev, s in zip(known, known[1:]):
        if s.project_id != prev.project_id:
            out.append(Switch(s.start, True, prev, s))
        elif s.session_id != prev.session_id:
            out.append(Switch(s.start, False, prev, s))
    return out


def _switches(engaged: list[SegmentFact]) -> tuple[int, int]:
    events = switch_events(engaged)
    cross = sum(e.cross for e in events)
    return cross, len(events) - cross


def _longest_run(segs: list[SegmentFact], project_id: int) -> int:
    best = run = away = 0
    prev_end: int | None = None
    for s in segs:
        if run and prev_end is not None:
            away += max(0, s.start - prev_end)  # time with no record counts as away
        prev_end = s.end
        if s.kind == "engaged" and s.project_id == project_id:
            if away >= RUN_BREAK_OUTSIDE_MS:
                run = 0
            run += s.end - s.start
            away = 0
        elif s.kind == "outside" and run:
            away += s.end - s.start
        else:
            run = away = 0
        best = max(best, run)
    return best


def wait_destination(turn: TurnFact, segs: list[SegmentFact], facts: Facts) -> tuple[str, int | None]:
    inside = [s for s in segs if s.kind == "engaged" and s.end > turn.start and s.start < turn.end]

    def same(s: SegmentFact) -> bool:
        if turn.project_id is not None:
            return s.project_id == turn.project_id
        return s.session_id == turn.session_id

    elsewhere = [s for s in inside if not same(s) and s.project_id is not None]
    new_hit = next((s.project_id for s in elsewhere if s.project_id in facts.projects
                    and is_new_project(facts.projects[s.project_id], facts.day)), None)
    if new_hit is not None:
        return "new", new_hit
    if elsewhere:
        return "existing", None
    if any(same(s) for s in inside):
        return "same", None
    return "idle", None


def _waits(facts: Facts, start: int, end: int) -> tuple[Counter[str], list[int]]:
    segs = sorted(facts.segments, key=lambda x: x.start)  # unclipped: see module doc
    destinations: Counter[str] = Counter()
    wait_new: list[int] = []
    for turn in facts.turns:
        # open turns are still running; ingest closes stale ones with reason=timeout
        if turn.end is None or turn.end - turn.start < MIN_WAIT_MS:
            continue
        if not (start <= turn.start < end):
            continue
        dest, new_id = wait_destination(turn, segs, facts)
        destinations[dest] += 1
        if new_id is not None and new_id not in wait_new:
            wait_new.append(new_id)
    return destinations, wait_new


def compute(facts: Facts) -> DayMetrics:
    start, end = facts.window or store.day_bounds(facts.day)
    segs = clip(facts.segments, start, end)
    engaged = [s for s in segs if s.kind == "engaged"]
    by_project: Counter[int] = Counter()
    unattributed = 0
    for s in engaged:
        if s.project_id is None:
            unattributed += s.end - s.start
        else:
            by_project[s.project_id] += s.end - s.start
    total = sum(by_project.values()) + unattributed

    intent = facts.intent
    # a declared main project that was deleted later leaves main_project_id NULL:
    # still declared, the report says so
    declared = intent is not None and not intent.skipped
    main_id = intent.main_project_id if declared else None
    side_id = intent.side_project_id if declared else None
    main_share = (by_project.get(main_id, 0) / total if total else 0.0) if main_id is not None else None
    longest = _longest_run(segs, main_id) if main_id is not None else None

    cross, same = _switches(engaged)
    new_projects = sorted(p.id for p in facts.projects.values()
                          if is_new_project(p, facts.day) and start <= p.first_seen_at < end)
    destinations, wait_new = _waits(facts, start, end)

    return DayMetrics(
        day=facts.day,
        engaged_ms_total=total,
        engaged_ms_by_project=dict(by_project),
        engaged_ms_unattributed=unattributed,
        projects_touched=len(by_project),
        intent_declared=declared,
        main_project_id=main_id,
        side_project_id=side_id,
        main_share=main_share,
        new_projects=new_projects,
        cross_switches=cross,
        same_switches=same,
        longest_main_run_ms=longest,
        waits_counted=sum(destinations.values()),
        wait_destinations=dict(destinations),
        wait_new_projects=wait_new,
    )


def day_metrics(conn: sqlite3.Connection, day: date) -> DayMetrics:
    return compute(load_facts(conn, day))
