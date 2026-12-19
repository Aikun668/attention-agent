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
