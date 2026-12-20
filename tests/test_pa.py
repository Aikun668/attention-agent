from attn import daemon, live
from attn.api.hub import StateHub
from attn.codex_state import DesktopRoute
from attn.foreground import FakeSampler, Sample
from attn.ingest import Ingest
from attn.rules.engine import Engine
from attn.rules.facts import set_mute

T0 = 1_800_000_000_000
S = 1000


def send(conn, sequence, at):
    ing = Ingest(conn)
    for i, sid in enumerate(sequence):
        ing.user_message("codex", sid, at + i * S, "sample", 6)


def test_pa_only_alerts_on_repeat_across_three_sessions(conn):
    engine = Engine(conn)
    engine.tick(T0)
    send(conn, "abc", T0 + S)
    assert engine.tick(T0 + 4 * S)["pa_alert"] is None
    send(conn, "ab", T0 + 5 * S)
    alert = engine.tick(T0 + 7 * S)["pa_alert"]
    assert (alert["sessions"], alert["switches"], alert["window_minutes"]) == (3, 4, 5)
    assert set(alert) == {"id", "ts", "expires_at", "sessions", "switches", "window_minutes"}
    assert engine.tick(T0 + 8 * S)["pa_alert"] == alert
    assert engine.tick(alert["expires_at"])["pa_alert"] is None
    send(conn, "cab", T0 + 25 * S)
    assert engine.tick(T0 + 29 * S)["pa_alert"] is None


def test_pa_same_thread_background_and_window_boundary_do_not_fake_switches(conn):
    engine = Engine(conn)
    engine.tick(T0)
    for sid in "xyz":
        Ingest(conn).prompt("codex", sid, T0 + S)
    send(conn, "aaaaabc", T0 + S)
    assert engine.tick(T0 + 9 * S)["pa_alert"] is None
    send(conn, "ab", T0 + 310 * S)
    assert engine.tick(T0 + 313 * S)["pa_alert"] is None


def test_pa_no_startup_or_muted_replay(conn):
    send(conn, "abcab", T0 - 8 * S)
    engine = Engine(conn)
    assert engine.tick(T0)["pa_alert"] is None
    assert engine.tick(T0 + S)["pa_alert"] is None
    assert engine.tick(T0 + 301 * S)["pa_alert"] is None
    set_mute(conn, T0 + 900 * S)
    send(conn, "abcab", T0 + 340 * S)
    assert engine.tick(T0 + 347 * S)["pa_alert"] is None
    set_mute(conn, None)
    assert engine.tick(T0 + 350 * S)["pa_alert"] is None
    assert engine.tick(T0 + 650 * S)["pa_alert"] is None
    send(conn, "abcab", T0 + 651 * S)
    assert engine.tick(T0 + 660 * S)["pa_alert"] is not None


def test_pa_after_continuous_stream_needs_new_burst_and_cooldown(conn):
    engine = Engine(conn)
    engine.tick(T0)
    send(conn, "abcab", T0 + S)
    assert engine.tick(T0 + 8 * S)["pa_alert"] is not None
    assert engine.tick(T0 + 310 * S)["pa_alert"] is None
    send(conn, "abcab", T0 + 330 * S)
    assert engine.tick(T0 + 337 * S)["pa_alert"] is None
    assert engine.tick(T0 + 640 * S)["pa_alert"] is None
    send(conn, "abcab", T0 + 650 * S)
    assert engine.tick(T0 + 660 * S)["pa_alert"] is not None


def foreground_run(conn, sequence):
    """Run both workers. Match the open visit before its 10-second checkpoint."""
    for sid in "abc":
        Ingest(conn).touch("codex", sid, T0)
    samples = [Sample(T0 + i * S, "Codex.exe", "", 0, DesktopRoute("codex_route", sid))
               for i, sid in enumerate(sequence)]
    sampler = daemon.SamplerWorker(conn, FakeSampler(samples))
    hub = StateHub()
    worker = daemon.RulesWorker(conn, hub)
    states = []
    for sample in samples:
        sampler.tick(False, sample.ts)
        worker.tick(False, sample.ts)
        states.append(hub.state())
    return states, worker, hub


def test_pa_focus_only_warms_then_alerts_even_between_two_chats(conn):
    states, worker, hub = foreground_run(conn, "aabbaaaba")
    assert [s["pa_warm"] for s in states] == [False] * 7 + [True, True]
    assert all(s["pa_alert"] is None for s in states[:-1])
    alert = states[-1]["pa_alert"]
    assert (alert["sessions"], alert["switches"], alert["window_minutes"]) == (2, 4, 5)
    assert states[-1]["counts"]["running"] == 0
    assert conn.execute("SELECT count(*) FROM user_messages").fetchone()[0] == 0
    worker.tick(False, T0 + 9 * S)
    assert hub.state()["pa_alert"] == alert
    worker.tick(True, T0 + 10 * S)
    assert not hub.state()["pa_warm"] and hub.state()["pa_alert"] is None
    worker.tick(False, T0 + 11 * S)
    assert hub.state()["pa_alert"] is None
    worker.tick(False, T0 + 310 * S)
    assert not hub.state()["pa_warm"] and hub.state()["pa_alert"] is None


def test_pa_mute_clears_bubble_but_leaves_warm_edge(conn):
    states, worker, hub = foreground_run(conn, "abcac")
    assert states[3]["pa_warm"]
    set_mute(conn, T0 + 600 * S)
    worker.tick(False, T0 + 5 * S)
    assert hub.state()["pa_warm"] and hub.state()["pa_alert"] is None
    set_mute(conn, None)
    worker.tick(False, T0 + 6 * S)
    assert hub.state()["pa_alert"] is None


def test_pa_ignores_unknown_idle_stale_and_duplicate_visits(conn):
    _, worker, hub = foreground_run(conn, "abca")
    # The fourth visit is still open. Close it before injecting the fifth.
    with conn:
        conn.execute("INSERT INTO focus_segments (started_at, ended_at, kind, session_id, match_level) "
                     "VALUES (?, ?, 'engaged', 'a', 'session')", (T0 + 3 * S, T0 + 4 * S))
    sample = {**live.read_sample(), "since": T0 + 4 * S, "ts": T0 + 4 * S, "session_id": "c"}
    for invalid in [dict(kind="idle"), dict(match_level="app"), dict(paused=True),
                    dict(session_id=None), dict(ts=T0, since=T0), dict(session_id="a")]:
        live.publish_sample({**sample, **invalid})
        worker.tick(False, T0 + 7 * S)
        assert hub.state()["pa_alert"] is None
    live.publish_sample(sample)
    worker.tick(False, T0 + 8 * S)
    assert hub.state()["pa_alert"]["switches"] == 4


def test_pa_never_adds_switches_across_input_sources(conn):
    _, worker, hub = foreground_run(conn, "abc")
    send(conn, "abc", T0 + S)
    worker.tick(False, T0 + 4 * S)
    assert not hub.state()["pa_warm"] and hub.state()["pa_alert"] is None
    send(conn, "a", T0 + 5 * S)
    worker.tick(False, T0 + 6 * S)
    assert hub.state()["pa_warm"] and hub.state()["pa_alert"] is None


def test_pa_checkpoint_is_not_a_second_visit_and_warmth_expires(conn):
    # At the tenth sample the open visit is in both SQLite and the live file.
    states, worker, hub = foreground_run(conn, "abcccccaaa")
    assert states[-1]["pa_warm"] and states[-1]["pa_alert"] is None
    worker.tick(False, T0 + 300 * S)
    assert hub.state()["pa_warm"]
    worker.tick(False, T0 + 301 * S)
    assert not hub.state()["pa_warm"]


def test_pa_startup_does_not_replay_persisted_switches(conn):
    foreground_run(conn, "abcabbbbbb")
    hub = StateHub()
    restarted = daemon.RulesWorker(conn, hub)
    for i in (10, 12):
        restarted.tick(False, T0 + i * S)
        assert hub.state()["pa_warm"] and hub.state()["pa_alert"] is None
