"""Rule signals against the 验收 B scenarios (pure functions, no database).

秒回 and 消息变短 were dropped from M1 along with the three-state line judgement: the
产品 only tracks whether a conversation is running and whether attention is scattered across
too many / switched too often (轮流发不看, 对话太多).
"""
from __future__ import annotations

from attn.rules import signals as sg
from attn.rules.config import DEFAULT, from_dict
from attn.rules.signals import Msg, Seg, Turn

S = 1000
MIN = 60 * S
NOW = 100 * MIN
_ids = iter(range(1, 10_000))


def msg(sid: str, ts: int, text: str = "请帮我把这个函数改成异步的并补测试") -> Msg:
    return Msg(next(_ids), sid, ts, len(text.strip()), text)


def answer(sid: str, start: int, end: int, chars: int = 1500) -> Turn:
    return Turn(sid, start, end, "complete", chars)


# ---------------------------------------------------------------- B3 轮流发不看

def rr_scene(dwell_ms: int = 0) -> tuple[list[Msg], list[Turn], list[Seg]]:
    turns, msgs, segs = [], [], []
    t0 = NOW - 9 * MIN
    for i, sid in enumerate(["a", "b", "c", "a", "b", "c"]):
        ts = t0 + i * MIN
        if i >= 3:  # each session already answered once, ~100 s of reading
            end = ts - dwell_ms - 10 * S if dwell_ms else ts - 20 * S
            turns.append(answer(sid, end - 30 * S, end, 1500))
            if dwell_ms:
                segs.append(Seg(end, end + dwell_ms, sid))
        msgs.append(msg(sid, ts))
    return msgs, turns, segs


def test_b3_hopping_without_reading_is_round_robin() -> None:
    msgs, turns, segs = rr_scene()
    r = sg.round_robin(msgs, turns, segs, NOW, DEFAULT)
    assert r.active and r.unread_replies == 3 and r.sessions == ("a", "b", "c")


def test_hopping_but_reading_each_is_not_round_robin() -> None:
    msgs, turns, segs = rr_scene(dwell_ms=60 * S)  # ≥ 50 % of 100 s
    assert not sg.round_robin(msgs, turns, segs, NOW, DEFAULT).active


def test_b3_colour_overload() -> None:
    assert sg.capsule_color(3, True, DEFAULT) == "overload"


# ---------------------------------------------------------------- B4 / B5 focus is fine

def test_b4_read_then_reply_single_line_all_quiet() -> None:
    turns = [answer("a", NOW - 6 * MIN, NOW - 4 * MIN, 1500)]
    segs = [Seg(NOW - 4 * MIN, NOW - MIN, "a")]
    msgs = [msg("a", NOW - MIN)]
    assert not sg.round_robin(msgs, turns, segs, NOW, DEFAULT).active
    lines = sg.active_lines(msgs, turns, segs, NOW, DEFAULT)
    assert len(lines) == 1 and sg.capsule_color(len(lines), False, DEFAULT) == "normal"


def test_b5_long_polish_in_one_session_never_coloured() -> None:
    # many acks in one session: never coloured, it never hops between sessions
    assert sg.capsule_color(1, False, DEFAULT) == "normal"
    msgs = [msg("a", NOW - i * MIN, "继续") for i in range(10)]
    assert not sg.round_robin(msgs, [], [], NOW, DEFAULT).active


# ---------------------------------------------------------------- lines, unread, colour, config

def test_active_lines_window_running_and_unread() -> None:
    turns = [Turn("run", NOW - 30 * MIN, None, None, None),
             answer("done", NOW - 5 * MIN, NOW - 2 * MIN, 1500)]
    msgs = [msg("done", NOW - 5 * MIN), msg("old", NOW - 20 * MIN)]
    lines = {x.session_id: x for x in sg.active_lines(msgs, turns, [], NOW, DEFAULT)}
    assert set(lines) == {"run", "done"}
    assert lines["run"].running and not lines["run"].unread
    assert lines["done"].unread and not lines["done"].running


def test_read_answer_is_not_unread() -> None:
    turns = [answer("a", NOW - 5 * MIN, NOW - 3 * MIN, 1500)]
    segs = [Seg(NOW - 3 * MIN, NOW - MIN, "a")]
    assert sg.unread_sessions([msg("a", NOW - 5 * MIN)], turns, segs, NOW, DEFAULT, {"a"}) == []


def test_colour_thresholds() -> None:
    assert sg.capsule_color(2, False, DEFAULT) == "normal"
    assert sg.capsule_color(3, False, DEFAULT) == "scattered"
    assert sg.capsule_color(5, False, DEFAULT) == "overload"


def test_config_overrides_and_rejects_bad_values() -> None:
    cfg = from_dict({"read_chars_per_s": 10, "lines_scattered": "x", "cooldown_s": True, "nope": 1})
    assert cfg.read_chars_per_s == 10.0 and cfg.lines_scattered == DEFAULT.lines_scattered
    assert cfg.cooldown_s == DEFAULT.cooldown_s
    assert from_dict(None) == DEFAULT
