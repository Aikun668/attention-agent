"""Today uses observed focus, not messages, and never invents a result."""
from datetime import datetime, timezone

from attn import live, today
from attn.rules.signals import Seg

DAY = int(datetime(2026, 12, 18, tzinfo=today.BEIJING).timestamp() * 1000)
STEP = 15 * 60_000


def sessions(c):
    c.executemany("INSERT INTO sessions (id,tool,title,started_at,last_seen_at) "
                  "VALUES (?, 'codex', ?, 0, 0)", [(s, '标题' + s) for s in "ABCDE"])


def visit(c, sid, start, end, level='session'):
    c.execute("INSERT INTO focus_segments (session_id,started_at,ended_at,kind,match_level) "
              "VALUES (?,?,?,'engaged',?)", (sid, DAY + start, DAY + end, level))


def turn(c, sid, start, end=None, reason="complete"):
    c.execute("INSERT INTO agent_turns(session_id,started_at,ended_at,end_reason) VALUES (?,?,?,?)",
              (sid, DAY + start, DAY + end if end is not None else None, reason if end is not None else None))


def test_empty_no_future_or_unmatched_focus(conn):
    sessions(conn)
    visit(conn, "A", -5000, 0)
    visit(conn, "A", 10, 50, 'project')
    visit(conn, "B", 5100, 5600)
    turn(conn, "A", 5000)
    data = today.summary(conn, DAY + 5000)
    assert not data["visits"] and not data["bins"] and not data["labels"]


def test_day_clip_current_checkpoint_and_time_away(conn):
    sessions(conn)
    visit(conn, "A", -7000, 500)
    visit(conn, "A", 1500, 1700)
    visit(conn, "B", 2100, 2200)
    live_visit = Seg(DAY + 2100, DAY + 3400, "B")
    d = today.summary(conn, DAY + 3200, live_visit)
    assert d["start"] == DAY and d["end"] == DAY + 3200
    assert d["labels"] == ["标题B", "标题A"]
    assert d["visits"] == [[DAY, DAY+500, 1], [DAY+1500, DAY+1700, 1], [DAY+2100, DAY+3200, 0]]
    assert d["bins"] == [dict(peak=0, running=0, complete=0, other=1)]
    assert conn.execute("SELECT COUNT(*) FROM focus_segments").fetchone()[0] == 3


def test_true_overlap_peaks_and_switch_target_at_that_instant(conn):
    sessions(conn)
    turn(conn, "A", -500, 2000)
    turn(conn, "B", 1000, STEP)
    turn(conn, "C", STEP, STEP + 2000)
    turn(conn, "D", STEP - 500, STEP + 500, "interrupted")
    visit(conn, "A", 0, 1200)
    visit(conn, "B", 1200, 2200)
    visit(conn, "A", 2200, STEP)
    visit(conn, "C", STEP, STEP + 600)
    visit(conn, "D", STEP + 600, STEP + 800)
    visit(conn, "B", STEP + 800, STEP + 900)
    d = today.summary(conn, DAY + STEP * 2)
    assert d["bins"] == [dict(peak=2, running=1, complete=1, other=0),
                         dict(peak=2, running=1, complete=1, other=1)]


def test_background_only_peak_dedup_and_timeout(conn):
    sessions(conn)
    turn(conn, "A", -2 * 3600000)
    turn(conn, "B", STEP, STEP * 3)
    turn(conn, "B", STEP + 3, STEP + 6)
    turn(conn, "C", STEP * 3)
    d = today.summary(conn, DAY + STEP * 4)
    assert d["start"] == DAY + STEP and not d["visits"]
    assert [b["peak"] for b in d["bins"]] == [1, 1, 1]
    assert not any(b["running"] for b in d["bins"])


def test_break_and_switch_into_old_result(conn):
    sessions(conn)
    turn(conn, "A", -15000, -2000)
    visit(conn, "C", 10, 100)
    visit(conn, "D", STEP, STEP + 100)
    visit(conn, "A", STEP + 100, STEP + 300)
    d = today.summary(conn, DAY + STEP + 500)
    assert d["bins"][1] == dict(peak=0, running=0, complete=1, other=0)


def test_uncheckpointed_visit_respects_pause_and_staleness(conn):
    sessions(conn)
    live.publish_sample(dict(since=DAY, ts=DAY+500, kind="engaged", match_level="session", session_id="E"))
    assert live.current_visit(DAY+600, True) is None
    assert live.current_visit(DAY+10000, False) is None
    data = today.summary(conn, DAY+600, live.current_visit(DAY+600, False))
    assert data["visits"] == [[DAY, DAY+600, 0]]


def test_split_at_noon_keeps_both_halves_and_orders_by_dwell(conn):
    sessions(conn)
    noon = 12 * 60 * 60_000
    visit(conn, "A", noon - 90_000, noon + 30_000)
    visit(conn, "B", noon + 30_000, noon + 100_000)
    visit(conn, "A", noon + 120_000, noon + 170_000)
    d = today.summary(conn, DAY + noon + 180_000)
    assert d["day"] == DAY
    assert d["periods"]["all"]["longest"] == d["visits"][0]
    am, pm = d["periods"]["am"], d["periods"]["pm"]
    assert am == dict(start=DAY + noon - STEP, end=DAY + noon, order=[0],
                      longest=[DAY + noon - 90_000, DAY + noon, 0])
    assert pm["start"] == am["end"]
    assert pm["end"] == d["end"]
    assert pm["longest"] == d["visits"][1]
    assert pm["order"] == [0, 1]  # A stayed 30 + 50 seconds, B stayed 70 in one go.
    assert d["bins"][1]["other"] == 2


def test_color_slot_survives_reranking_title_change_and_identical_titles(conn):
    sessions(conn)
    visit(conn, "A", 0, 3000)
    visit(conn, "B", 3000, 4000)
    before = today.summary(conn, DAY + 4000)
    assert before["slots"] == [0, 1]
    long_name = "重名对话" * 32
    conn.execute("UPDATE sessions SET title=?", (long_name,))
    after = today.summary(conn, DAY + 15000, Seg(DAY + 3000, DAY + 16000, "B"))
    assert after["labels"] == [long_name, long_name]
    assert after["slots"] == [1, 0]
    assert after["periods"]["all"]["longest"] == [DAY + 3000, DAY + 15000, 0]
    assert after["periods"]["pm"]["longest"] is None
    assert after["periods"]["pm"]["order"] == []
    assert after["periods"]["pm"]["start"] == after["periods"]["pm"]["end"]


def test_overnight_and_exact_boundary(conn):
    sessions(conn)
    visit(conn, "A", 19 * 3600000, 21 * 3600000)
    d = today.summary(conn, DAY + 20 * 3600000)
    assert d["periods"]["am"]["order"] == []
    assert d["periods"]["pm"] == d["periods"]["all"]
    assert d["periods"]["pm"]["longest"] == [DAY + 19 * 3600000, d["end"], 0]
    new = today.summary(conn, DAY + 24 * 3600000)
    assert new["day"] != d["day"]
    assert all(p["start"] == p["end"] and p["longest"] is None for p in new["periods"].values())


def test_calendar_day_is_beijing_midnight_and_noon(conn):
    # 16:00 UTC == 00:00 Beijing; 04:00 UTC == noon Beijing.
    midnight = int(datetime(2026, 12, 19, 16, tzinfo=timezone.utc).timestamp() * 1000)
    hour = 3600000
    offset = midnight - DAY
    sessions(conn)
    visit(conn, "A", offset - hour, offset - hour // 2)
    visit(conn, "B", offset + 10 * hour, offset + 11 * hour)
    before_noon = today.summary(conn, midnight + 12 * hour - 60000)
    assert before_noon["day"] == midnight
    assert before_noon["periods"]["pm"]["start"] == before_noon["periods"]["pm"]["end"]
    at_noon = today.summary(conn, midnight + 12 * hour)
    assert at_noon["periods"]["pm"]["start"] == at_noon["periods"]["pm"]["end"]
    afternoon = today.summary(conn, midnight + 14 * hour)
    assert afternoon["labels"] == ["\u6807\u9898B"]
    assert afternoon["periods"]["all"]["order"] == [0]
    assert afternoon["periods"]["pm"]["start"] == midnight + 12 * hour
    assert afternoon["periods"]["pm"]["order"] == []
    assert afternoon["periods"]["pm"]["longest"] is None
    next_midnight = midnight + 24 * hour
    assert today.summary(conn, next_midnight - 60000)["day"] == midnight
    new_day = today.summary(conn, next_midnight)
    assert new_day["day"] == next_midnight
    assert new_day["visits"] == []

def test_background_work_crossing_noon_counts_on_both_sides(conn):
    sessions(conn)
    noon = 12 * 60 * 60_000
    turn(conn, "A", noon - 30_000, noon + 30_000)
    d = today.summary(conn, DAY + noon + STEP * 2)
    assert d["periods"]["am"]["end"] == DAY + noon
    assert d["periods"]["pm"]["start"] == DAY + noon
    assert [b["peak"] for b in d["bins"]] == [1, 1, 0]
    assert d["visits"] == []
