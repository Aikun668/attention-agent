"""Rule engine over a real database (验收 B3–B6, mute). 秒回/消息变短 (B1/B2) 被去掉了，现在只剩轮流发不看和对话太多两个信号。"""
from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from attn import resolver
from attn.ingest import Ingest
from attn.rules import engine as eng
from attn.rules import facts
from attn.rules.config import DEFAULT

S = 1000
MIN = 60 * S
T0 = 1_800_000_000_000  # a fixed "now" far from day boundaries is not needed: rules are relative
LONG = "请帮我把这个函数改成异步的，顺便补上测试和类型注解"


@pytest.fixture(autouse=True)
def _no_git(monkeypatch) -> None:
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)


class Scene:
    """Drive Ingest the way the collectors do: prompt + message, then the answer."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.ing = Ingest(conn)

    def say(self, sid: str, ts: int, text: str = LONG) -> None:
        self.ing.prompt("claude", sid, ts)
        self.ing.user_message("claude", sid, ts, text, len(text.strip()))

    def answer(self, sid: str, ts: int, chars: int = 1500) -> None:
        self.ing.turn_end("claude", sid, ts, "complete")
        self.ing.record_output(sid, ts, chars)


def engine(conn: sqlite3.Connection, **cfg) -> eng.Engine:
    e = eng.Engine(conn, load_config=lambda: replace(DEFAULT, **cfg))
    e.tick(T0 - 60 * MIN)  # the startup tick: nothing in the window yet
    return e


def kinds(e: eng.Engine) -> list[tuple[str, int, str | None]]:
    return [(t["kind"], t["level"], t["why"]) for t in reversed(e.recent_triggers())]


def alerts(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("SELECT kind, level FROM alerts ORDER BY id")]


def test_b3_round_robin_alerts_and_overloads(conn) -> None:
    sc, e = Scene(conn), engine(conn)
    for sid in "abc":
        sc.say(sid, T0)
    for i, sid in enumerate("abc"):
        sc.answer(sid, T0 + 2 * MIN + i * S)
    for i, sid in enumerate("abc"):
        sc.say(sid, T0 + 2 * MIN + 30 * S + i * 10 * S)
    state = e.tick(T0 + 3 * MIN)
    assert state["signals"]["round_robin"]["active"]
    assert state["color"] == "overload"
    assert ("round_robin", 2) in alerts(conn)
    assert state["counts"]["lines"] == 3


def test_b4_read_then_reply_single_line_quiet(conn) -> None:
    sc, e = Scene(conn), engine(conn)
    sc.say("a", T0)
    sc.answer("a", T0 + MIN)
    sc.say("a", T0 + 4 * MIN)
    state = e.tick(T0 + 4 * MIN + S)
    assert kinds(e) == [] and alerts(conn) == [] and state["color"] == "normal"


def test_b5_long_polish_one_session_no_alert(conn) -> None:
    sc, e = Scene(conn), engine(conn)
    for i in range(12):
        sc.say("a", T0 + i * MIN, "继续")
        sc.answer("a", T0 + i * MIN + 30 * S, 800)
        e.tick(T0 + i * MIN + 40 * S)
    assert alerts(conn) == []
    assert all(level == 0 for _, level, _ in kinds(e))


def test_b6_cooldown_suppresses_repeat(conn) -> None:
    sc, e = Scene(conn), engine(conn)
    for sid in "abc":
        sc.say(sid, T0)
    for i, sid in enumerate("abc"):
        sc.answer(sid, T0 + 2 * MIN + i * S)
    for i, sid in enumerate("abc"):
        sc.say(sid, T0 + 2 * MIN + 30 * S + i * 10 * S)
    e.tick(T0 + 3 * MIN)  # first round-robin alert, level 2
    # a later hop among the same sessions, still well within the cooldown window
    for i, sid in enumerate("abc"):
        sc.say(sid, T0 + 4 * MIN + i * 10 * S)
    e.tick(T0 + 4 * MIN + 40 * S)
    assert [x for x in kinds(e) if x[0] == "round_robin"] == [("round_robin", 2, None),
                                                               ("round_robin", 0, "cooldown")]
    assert alerts(conn).count(("round_robin", 2)) == 1


def test_mute_caps_at_colour(conn) -> None:
    sc, e = Scene(conn), engine(conn)
    facts.set_mute(conn, T0 + 60 * MIN)
    for sid in "abc":
        sc.say(sid, T0)
    for i, sid in enumerate("abc"):
        sc.answer(sid, T0 + 2 * MIN + i * S)
    for i, sid in enumerate("abc"):
        sc.say(sid, T0 + 2 * MIN + 30 * S + i * 10 * S)
    state = e.tick(T0 + 3 * MIN)
    assert ("round_robin", 1, "muted") in kinds(e)
    assert state["alert"] is None and state["muted_until"] == T0 + 60 * MIN
    facts.set_mute(conn, None)
    assert facts.muted_until(conn, T0) is None


def test_startup_tick_never_alerts(conn) -> None:
    sc = Scene(conn)
    for sid in "ab":
        sc.say(sid, T0)
    sc.answer("a", T0 + 2 * MIN)
    sc.answer("b", T0 + 2 * MIN + 10 * S)
    sc.say("a", T0 + 2 * MIN + 30 * S)
    sc.say("b", T0 + 2 * MIN + 40 * S)
    sc.say("a", T0 + 2 * MIN + 50 * S)
    e = eng.Engine(conn, load_config=lambda: DEFAULT)
    e.tick(T0 + 3 * MIN)
    assert alerts(conn) == [] and kinds(e)[0][2] == "startup"
    e.tick(T0 + 3 * MIN + 2 * S)
    assert len(kinds(e)) == 1  # not fired again


def test_too_many_lines_fires_on_rising_edge(conn) -> None:
    sc, e = Scene(conn), engine(conn)
    for sid in "abc":
        sc.say(sid, T0)
    e.tick(T0 + S)
    e.tick(T0 + 2 * S)
    assert [k for k, _, _ in kinds(e)].count("too_many_lines") == 1


def test_user_action_in_state(conn) -> None:
    sc, e = Scene(conn), engine(conn)
    sc.say("a", T0, "好")
    e.tick(T0 + S)
    aid = eng.record_alert(conn, T0, 2, "round_robin", "t", ("a",))
    assert eng.set_user_action(conn, aid, "ack")
    assert eng.current_alert(conn, T0) is None
    with pytest.raises(ValueError):
        eng.set_user_action(conn, aid, "bad")
