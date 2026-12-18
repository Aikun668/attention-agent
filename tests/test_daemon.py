from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from attn import collect, control, daemon, live, paths, resolver
from attn.foreground import FakeSampler, Sample
from attn.ingest import Ingest
from tests.test_collectors import completed, meta, started, write_lines

S = 1000
MIN = 60_000
WT = "WindowsTerminal.exe"


def seg_rows(conn) -> list[tuple]:
    rows = conn.execute("select started_at, ended_at, kind, session_id from focus_segments "
                        "order by started_at")
    return [tuple(r) for r in rows]


def turn_counts(conn) -> dict[str, int]:
    rows = conn.execute("select session_id, count(*) from agent_turns group by session_id")
    return {r[0]: r[1] for r in rows}


def title_of(conn, sid: str) -> str | None:
    row = conn.execute("select title from sessions where id = ?", (sid,)).fetchone()
    return row[0] if row else None


def title_rec(title: str) -> dict:
    return {"type": "ai-title", "aiTitle": title, "sessionId": "s1"}


def wt(t: int, title: str = "✳ Fix login") -> Sample:
    return Sample(t * S, WT, title, 0.0)


@pytest.fixture
def session(conn, tmp_path: Path, monkeypatch) -> str:
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
    work = tmp_path / "proj"
    work.mkdir()
    Ingest(conn).touch("claude", "s1", 0, cwd=str(work), title="Fix login")
    return "s1"


# ---------------------------------------------------------------- single instance

class TestInstanceLock:
    def test_second_instance_cannot_take_the_lock(self, tmp_path: Path):
        path = tmp_path / "attnd.lock"
        a, b = daemon.InstanceLock(path), daemon.InstanceLock(path)
        assert a.acquire()
        assert not b.acquire()
        a.release()
        assert b.acquire()
        b.release()

    def test_release_without_acquire_is_harmless(self, tmp_path: Path):
        lock = daemon.InstanceLock(tmp_path / "x.lock")
        lock.release()
        assert lock.acquire()
        lock.release()

    def test_lock_lives_in_attn_home(self):
        assert daemon.lock_path().parent == paths.attn_home()


# ---------------------------------------------------------------- foreground sampling

class TestSamplerWorker:
    def test_samples_become_segments(self, conn, session):
        w = daemon.SamplerWorker(conn, FakeSampler([wt(t) for t in range(10)]))
        for t in range(10):
            w.tick(False, t * S)
        w.close(10 * S)
        assert seg_rows(conn) == [(0, 10 * S, "engaged", "s1")]

    def test_open_segment_is_checkpointed(self, conn, session):
        w = daemon.SamplerWorker(conn, FakeSampler([wt(t) for t in range(30)]))
        for t in range(30):
            w.tick(False, t * S)
        rows = seg_rows(conn)  # no close(): what a crash would leave behind
        assert len(rows) == 1 and rows[0][2] == "engaged"
        assert rows[0][1] >= (30 - daemon.CHECKPOINT_EVERY) * S

    def test_nothing_recorded_while_paused(self, conn, session):
        w = daemon.SamplerWorker(conn, FakeSampler([wt(t) for t in range(40)]))
        for t in range(10):
            w.tick(False, t * S)
        for t in range(10, 30):
            w.tick(True, t * S)
        for t in range(30, 40):
            w.tick(False, t * S)
        w.close(40 * S)
        assert seg_rows(conn) == [(0, 10 * S, "engaged", "s1"), (30 * S, 40 * S, "engaged", "s1")]

    def test_new_session_titles_are_picked_up(self, conn, session):
        w = daemon.SamplerWorker(conn, FakeSampler([wt(t, "✳ Later") for t in range(20)]))
        Ingest(conn).touch("claude", "s2", 0, title="Later")
        for t in range(20):
            w.tick(False, t * S)
        w.close(20 * S)
        assert seg_rows(conn)[-1][3] == "s2"

    def test_missing_sample_is_ignored(self, conn, session):
        w = daemon.SamplerWorker(conn, FakeSampler([]))
        w.tick(False, 0)
        w.close(S)
        assert seg_rows(conn) == []


# ---------------------------------------------------------------- collection

@pytest.fixture
def sources(tmp_path: Path, monkeypatch) -> dict:
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
    work = tmp_path / "proj"
    work.mkdir()
    claude_dir, codex_dir = tmp_path / "claude_projects", tmp_path / "codex"
    return {"work": work, "claude_dir": claude_dir, "codex_dir": codex_dir,
            "rollout": codex_dir / "sessions" / "2026" / "12" / "14" / "rollout-x.jsonl",
            "transcript": claude_dir / "D--proj" / "s1.jsonl"}


def collector_worker(conn, src: dict) -> daemon.CollectorWorker:
    cs = collect.CollectorSet(conn, claude_projects_dir=src["claude_dir"], codex_dir=src["codex_dir"],
                              history_cutoff=0)
    return daemon.CollectorWorker(cs)


class TestCollectorWorker:
    def test_d3_nothing_written_during_pause_is_read_later(self, conn, sources):
        """验收 D3：暂停期间写入的 rollout / transcript，恢复后也不会被补读。"""
        write_lines(sources["rollout"], [meta(str(sources["work"])), started(MIN, "t1"),
                                         completed(2 * MIN, "t1")])
        write_lines(sources["transcript"], [title_rec("Before")])
        w = collector_worker(conn, sources)
        w.tick(False, 3 * MIN)
        assert turn_counts(conn) == {"c1": 1}
        assert title_of(conn, "s1") == "Before"

        w.tick(True, 4 * MIN)
        write_lines(sources["rollout"], [started(5 * MIN, "t2"), completed(6 * MIN, "t2")])
        write_lines(sources["transcript"], [title_rec("During pause")])
        w.tick(True, 7 * MIN)
        w.tick(False, 8 * MIN)
        assert turn_counts(conn) == {"c1": 1}
        assert title_of(conn, "s1") == "Before"

        write_lines(sources["rollout"], [started(9 * MIN, "t3")])
        write_lines(sources["transcript"], [title_rec("After")])
        w.tick(False, 10 * MIN)
        assert turn_counts(conn) == {"c1": 2}
        assert title_of(conn, "s1") == "After"

    def test_starting_paused_reads_nothing(self, conn, sources):
        write_lines(sources["rollout"], [meta(str(sources["work"])), started(MIN, "t1")])
        w = collector_worker(conn, sources)
        w.tick(True, 2 * MIN)
        w.tick(False, 3 * MIN)
        assert turn_counts(conn) == {}
        w.close(4 * MIN)


# ---------------------------------------------------------------- loop and main

class TestRunLoop:
    def test_ticks_until_stopped_then_closes(self, tmp_path: Path):
        stop = threading.Event()
        seen: list = []

        class W:
            def __init__(self, conn):
                assert conn.execute("select count(*) from projects").fetchone()[0] == 0

            def tick(self, paused, now):
                seen.append((paused, now))
                if len(seen) == 3:
                    stop.set()

            def close(self, now):
                seen.append(("closed", now))

        daemon.run_loop(W, tmp_path / "loop.db", 0, stop, clock=lambda: 42, is_paused=lambda: True)
        assert seen == [(True, 42)] * 3 + [("closed", 42)]

    def test_failing_tick_does_not_stop_the_loop(self, tmp_path: Path):
        stop = threading.Event()
        calls: list[int] = []

        class W:
            def __init__(self, conn):
                pass

            def tick(self, paused, now):
                calls.append(now)
                if len(calls) == 1:
                    raise RuntimeError("boom")
                stop.set()

            def close(self, now):
                raise OSError("disk")

        daemon.run_loop(W, tmp_path / "loop.db", 0, stop, clock=lambda: 1, is_paused=lambda: False)
        assert calls == [1, 1]


class TestMain:
    def test_exits_when_another_instance_runs(self):
        held = daemon.InstanceLock(daemon.lock_path())
        assert held.acquire()
        try:
            assert daemon.main(wait=lambda db, stop: pytest.fail("UI must not start")) \
                == daemon.EXIT_ALREADY_RUNNING
        finally:
            held.release()

    def test_runs_both_workers_until_ui_returns(self, tmp_path: Path):
        sampled, collected = threading.Event(), threading.Event()

        class Sampler:
            def sample(self, ts):
                sampled.set()
                return None

        def collectors(conn):
            cs = collect.CollectorSet(conn, claude_projects_dir=tmp_path / "x", codex_dir=tmp_path / "y")
            inner = cs.run_once

            def run_once(now=None):
                collected.set()
                return inner(now)

            cs.run_once = run_once
            return cs

        def ui(db, stop):
            assert db == paths.db_path() and db.exists()
            assert sampled.wait(5) and collected.wait(5)
            assert not daemon.InstanceLock(daemon.lock_path()).acquire()

        assert daemon.main(wait=ui, sampler_factory=Sampler, collectors_factory=collectors) == 0
        lock = daemon.InstanceLock(daemon.lock_path())
        assert lock.acquire()
        lock.release()


# ---------------------------------------------------------------- live snapshots, pid, stop request

def test_sampler_publishes_each_tick(conn, session):
    snaps: list[dict] = []
    w = daemon.SamplerWorker(conn, FakeSampler([wt(0)]), publish=snaps.append)
    w.tick(False, 0)
    assert snaps[-1]["app"] == WT and snaps[-1]["kind"] == "engaged" and not snaps[-1]["paused"]
    assert snaps[-1]["idle_threshold_s"] == 300
    w.tick(True, S)
    assert snaps[-1]["paused"] and snaps[-1]["app"] is None and snaps[-1]["ts"] == S


def test_collector_publishes_stats(conn, sources):
    w = collector_worker(conn, sources)
    w.tick(False, 1000)
    snap = live.read_collect()
    assert snap["sources"]["hooks"]["last_poll_at"] == 1000 and not snap["paused"]
    w.tick(True, 2000)
    snap = live.read_collect()
    assert snap["paused"] and snap["ts"] == 2000


def test_main_writes_pid_and_clears_stale_stop_request(tmp_path: Path):
    control.request_stop()
    seen = {}

    class Sampler:
        def sample(self, ts):
            return None

    def ui(db, stop):
        seen["pid"] = daemon.pid_path().read_text(encoding="utf-8")
        seen["stop"] = control.stop_requested()

    assert daemon.main(wait=ui, sampler_factory=Sampler,
                       collectors_factory=lambda c: collect.CollectorSet(
                           c, claude_projects_dir=tmp_path / "x", codex_dir=tmp_path / "y")) == 0
    assert seen == {"pid": str(os.getpid()), "stop": False}
    assert not daemon.pid_path().exists()


def test_wait_for_stop_returns_on_stop_request():
    from attn import control
    stop = threading.Event()
    control.request_stop()
    daemon.wait_for_stop(Path("."), stop)
    assert not control.stop_requested()


def test_wait_for_stop_returns_when_stop_set():
    stop = threading.Event()
    stop.set()
    daemon.wait_for_stop(Path("."), stop)


def test_rules_worker_publishes_state(conn):
    from attn.api.hub import StateHub
    hub = StateHub()
    w = daemon.RulesWorker(conn, hub)
    w.tick(False, 1_800_000_000_000)
    state = hub.state()
    assert state["color"] == "normal" and state["paused"] is False and hub.triggers() == []
