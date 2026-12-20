"""The rule engine (技术方案 6): every tick, facts -> state for the island, plus alerts.

A *trigger* is a signal firing for something new (a new unread hop, the line count crossing
the threshold). Each trigger gets a level:

  0  only recorded: a single active line (focus is fine, 验收 B4/B5), the same kind
     inside its cooldown (验收 B6), or the very first tick after attnd starts
  2  the island says one sentence: round robin, too many lines

秒回 and 消息变短 were dropped from M1 (判断"是否敷衍"不是这个产品要做的事)，现在只剩
"轮流发不看"和"对话太多"两个信号。Level 1+ triggers are written to `alerts`; every trigger
goes to the in-memory trigger log the status view shows. Level 3 (blocking a prompt) is M3;
the state already carries `unread` for it.
"""
from __future__ import annotations

import json
import sqlite3
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from attn import store
from attn.rules import config as rules_config
from attn.rules import facts as facts_mod
from attn.rules import signals as sg
from attn.rules.config import RulesConfig
from attn.rules.facts import Facts
from attn.rules.pa import PersonalAttention

LOG_SIZE = 50
ALERT_SHOW_MS = 15_000  # how long a level-2 alert stays "current" for the island
LEVEL_BY_KIND = {"round_robin": 2, "too_many_lines": 2}
KINDS = tuple(LEVEL_BY_KIND)


@dataclass(frozen=True)
class Trigger:
    kind: str
    key: str               # what makes it new (message id, ...)
    text: str
    session_ids: tuple[str, ...]
    detail: dict


# ---------------------------------------------------------------- labels and texts

def session_label(f: Facts, sid: str) -> str:
    s = f.sessions.get(sid)
    if s is None:
        return sid[:8]
    if s.title:
        # Use the same sidebar name as the island (6f395a1).
        if s.tool == "codex":
            return s.title
        return s.title if len(s.title) <= 16 else s.title[:15] + "…"
    project = f.projects.get(s.project_id) if s.project_id is not None else None
    return f"{project or s.tool} · {sid[:6]}"


def _rr_text(n: int) -> str:
    return f"{n} 个窗口的输出你都还没看"


# ---------------------------------------------------------------- engine

class Engine:
    def __init__(self, conn: sqlite3.Connection,
                 load_config: Callable[[], RulesConfig] = rules_config.load) -> None:
        self._conn = conn
        self._load_config = load_config
        self._log: deque[dict] = deque(maxlen=LOG_SIZE)
        self._seen: set[tuple[str, str]] = set()
        self._last_alert: dict[str, int] = {}
        self._too_many = False
        self._ticks = 0
        self._pa = PersonalAttention()

    # ------------------------------------------------------------ public

    def tick(self, now: int, *, current_visit: sg.Seg | None = None, paused: bool = False) -> dict:
        cfg = self._load_config()
        f = facts_mod.load(self._conn, now, cfg)
        lines = sg.active_lines(f.msgs, f.turns, f.segs, now, cfg)
        rr = sg.round_robin(f.msgs, f.turns, f.segs, now, cfg)
        triggers = self._detect(f, cfg, lines, rr)
        first = self._ticks == 0
        self._ticks += 1
        for t in triggers:
            self._fire(t, now, cfg, len(lines), f.muted_until, first)
        color = sg.capsule_color(len(lines), rr.active, cfg)
        state = self._state(f, cfg, lines, rr, color, now)
        visits = f.segs if current_visit is None else [*f.segs, current_visit]
        state["pa_alert"] = self._pa.tick(f.msgs, visits, now, f.muted_until, paused)
        state["pa_warm"] = self._pa.warm
        return state

    def recent_triggers(self) -> list[dict]:
        return list(reversed(self._log))

    # ------------------------------------------------------------ detection

    def _detect(self, f: Facts, cfg: RulesConfig, lines: list[sg.Line],
               rr: sg.RoundRobin) -> list[Trigger]:
        out = []
        if rr.active and rr.last_msg_id is not None:
            out.append(Trigger("round_robin", str(rr.last_msg_id), _rr_text(len(rr.sessions)), rr.sessions,
                               {"unread_replies": rr.unread_replies}))
        too_many = len(lines) >= cfg.lines_scattered
        if too_many and not self._too_many:
            out.append(Trigger("too_many_lines", f"{f.now}", f"同时开着 {len(lines)} 个对话",
                               tuple(x.session_id for x in lines), {"lines": len(lines),
                                                                    "threshold": cfg.lines_scattered}))
        self._too_many = too_many
        return [t for t in out if (t.kind, t.key) not in self._seen]

    def _fire(self, t: Trigger, now: int, cfg: RulesConfig, lines: int, muted_until: int | None,
              first: bool) -> None:
        self._seen.add((t.kind, t.key))
        level, why = LEVEL_BY_KIND[t.kind], None
        if first:
            level, why = 0, "startup"
        elif lines <= 1:
            level, why = 0, "focus"
        elif now - self._last_alert.get(t.kind, -10**15) < cfg.cooldown_s * 1000:
            level, why = 0, "cooldown"
        elif muted_until is not None and level > 1:
            level, why = 1, "muted"
        alert_id = None
        if level >= 1:
            self._last_alert[t.kind] = now
            alert_id = record_alert(self._conn, now, level, t.kind, t.text, t.session_ids)
        self._log.append({"ts": now, "kind": t.kind, "level": level, "why": why, "text": t.text,
                          "session_ids": list(t.session_ids), "detail": t.detail, "alert_id": alert_id})

    # ------------------------------------------------------------ state

    def _state(self, f: Facts, cfg: RulesConfig, lines: list[sg.Line], rr: sg.RoundRobin,
              color: str, now: int) -> dict:
        line_rows = []
        for x in lines:
            s = f.sessions.get(x.session_id)
            pid = s.project_id if s else None
            line_rows.append({
                "session_id": x.session_id, "label": session_label(f, x.session_id),
                "tool": s.tool if s else None, "project_id": pid, "project": f.projects.get(pid),
                "main": pid is not None and pid == f.main_project_id,
                "running": x.running, "unread": x.unread,
                "last_activity": x.last_activity})
        projects: dict[object, dict] = {}
        for r in line_rows:
            p = projects.setdefault(r["project_id"], {"project_id": r["project_id"],
                                                      "name": r["project"] or "未归类",
                                                      "main": r["main"], "lines": 0})
            p["lines"] += 1
        return {
            "ts": now,
            "color": color,
            "muted_until": f.muted_until,
            "main_project_id": f.main_project_id,
            "counts": {"lines": len(lines), "projects": len(projects),
                       "off_main": sum(1 for r in line_rows if not r["main"]) if f.main_project_id else 0,
                       "running": sum(r["running"] for r in line_rows),
                       "unread": sum(r["unread"] for r in line_rows)},
            "lines": line_rows,
            "projects": list(projects.values()),
            "signals": {
                "round_robin": {"active": rr.active, "unread_replies": rr.unread_replies,
                                "sessions": list(rr.sessions), "need": cfg.rr_min_unread},
                "too_many_lines": {"active": len(lines) >= cfg.lines_scattered, "lines": len(lines),
                                   "threshold": cfg.lines_scattered, "overload": cfg.lines_overload},
            },
            "alert": current_alert(self._conn, now),
            "triggers": self.recent_triggers()[:20],
        }


# ---------------------------------------------------------------- alerts table

USER_ACTIONS = frozenset({"go_back", "ack", "pass", "none"})


def record_alert(conn: sqlite3.Connection, ts: int, level: int, kind: str, text: str,
                 session_ids: tuple[str, ...]) -> int:
    with conn:
        cur = conn.execute("INSERT INTO alerts (ts, level, kind, text, session_ids) VALUES (?, ?, ?, ?, ?)",
                           (ts, level, kind, text, json.dumps(list(session_ids))))
    return cur.lastrowid


def set_user_action(conn: sqlite3.Connection, alert_id: int, action: str) -> bool:
    if action not in USER_ACTIONS:
        raise ValueError(f"unknown user action: {action!r}")
    with conn:
        cur = conn.execute("UPDATE alerts SET user_action = ? WHERE id = ?", (action, alert_id))
    return cur.rowcount == 1


def _alert_row(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "ts": r["ts"], "level": r["level"], "kind": r["kind"], "text": r["text"],
            "session_ids": json.loads(r["session_ids"]), "user_action": r["user_action"]}


def current_alert(conn: sqlite3.Connection, now: int) -> dict | None:
    """The level-2 alert the island should show now, if any (newest, unanswered, recent)."""
    r = conn.execute("SELECT * FROM alerts WHERE level >= 2 AND user_action = 'none' AND ts >= ? "
                     "ORDER BY ts DESC, id DESC LIMIT 1", (now - ALERT_SHOW_MS,)).fetchone()
    return _alert_row(r) if r else None


def list_alerts(conn: sqlite3.Connection, since: int, limit: int = 50) -> list[dict]:
    rows = conn.execute("SELECT * FROM alerts WHERE ts >= ? ORDER BY ts DESC, id DESC LIMIT ?",
                        (since, limit))
    return [_alert_row(r) for r in rows]


def now_ms() -> int:
    return store.now_ms()
