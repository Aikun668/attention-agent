"""attnd, the resident process (技术方案 3, 8).

Threads, each with its own SQLite connection:
  - attn-sampler: one foreground sample per second -> SegmentBuilder
  - attn-collect: every COLLECT_INTERVAL_S, poll hook inbox / transcripts / rollouts / git
  - attn-rules:   every RULES_INTERVAL_S, the rule engine -> StateHub (M1)
  - attn-api:     local HTTP + WebSocket on 127.0.0.1 (attn.api.server), reads the hub
  - main thread:  waits for a stop request (`attn teardown`); there is no UI in attnd,
                  the island (M2) is a separate process that talks to the API

Pause (技术方案 7, 验收 D3) is the flag file shared with `attn pause` and attn-hook:
  - sampler: the open segment is closed and no samples are taken
  - collector: transcript and rollout offsets are moved to the end on every tick
    while paused and once more on resume, so nothing written during the pause is
    ever read. The hook inbox is left alone: attn-hook writes nothing while paused.

Only one attnd runs at a time: it holds an exclusive lock on <ATTN_HOME>/attnd.lock
for its whole life; the OS drops the lock if the process dies. It writes its pid to
<ATTN_HOME>/attnd.pid (for `attn teardown`) and clears a stale stop request at start.

Both workers also overwrite a live snapshot every tick (attn.live) for the
实时状态 window and `attn status`.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import IO, Protocol

from attn import collect, control, live, paths, store
from attn.api.hub import StateHub
from attn.codex_state import DesktopRoute
from attn.rules.engine import Engine
from attn.foreground import Sample
from attn.segments import SegmentBuilder

if sys.platform == "win32":
    import msvcrt
else:  # pragma: no cover - development on other platforms only
    import fcntl

log = logging.getLogger(__name__)

SAMPLE_INTERVAL_S = 1.0
COLLECT_INTERVAL_S = 5.0
RULES_INTERVAL_S = 2.0
STOP_POLL_S = 1.0
REFRESH_EVERY = 5  # sampler ticks between Matcher.refresh() (new session titles, projects)
CHECKPOINT_EVERY = 10  # sampler ticks between checkpoints: a crash loses at most this many seconds
JOIN_TIMEOUT_S = 10.0
EXIT_ALREADY_RUNNING = 3
LOG_MAX_BYTES = 1_000_000


class Sampler(Protocol):
    def sample(self, ts: int) -> Sample | None: ...


class Worker(Protocol):
    def tick(self, paused: bool, now: int) -> None: ...

    def close(self, now: int) -> None: ...


# ---------------------------------------------------------------- single instance

def lock_path() -> Path:
    return paths.attn_home() / "attnd.lock"


def pid_path() -> Path:
    return paths.attn_home() / "attnd.pid"


class InstanceLock:
    """Non-blocking exclusive lock on a file (one byte, msvcrt on Windows)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fh: IO[bytes] | None = None

    def acquire(self) -> bool:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self._path, "a+b")
        try:
            fh.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            fh.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:  # pragma: no cover - closing the handle releases it anyway
            pass
        finally:
            fh.close()


# ---------------------------------------------------------------- workers

Publish = Callable[[dict], None]


class SamplerWorker:
    def __init__(self, conn: sqlite3.Connection, sampler: Sampler, publish: Publish | None = None) -> None:
        self._sampler = sampler
        self._publish = publish or live.publish_sample
        self._builder = SegmentBuilder(conn)
        self._ticks = 0
        self._paused = False
        self._last_route: DesktopRoute | None = None
        self._away = False
        self._pending: Sample | None = None

    def _sample_with_route_check(self, now: int) -> Sample | None:
        """The desktop can still report the previous route on regaining focus.

        On a return to the same ID, withhold one sample. If the next sample
        agrees, keep the original entry time. Never delay in-app switches.
        """
        sample = self._sampler.sample(now)
        route = sample.codex if sample else None
        if self._pending is not None:
            prev, self._pending = self._pending, None
            if prev.codex == route and 0 < now - prev.ts <= 2_000:
                self._builder.add(prev)
        if not route:
            self._away = True
        else:
            if self._away and route.session_id and route == self._last_route:
                self._builder.flush(now)
                self._pending = sample
                sample = replace(sample, codex=DesktopRoute("route_checking"))
            self._last_route = route
            self._away = False
        return sample

    def tick(self, paused: bool, now: int) -> None:
        if paused:
            if not self._paused:
                self._builder.flush(now)
                self._pending = self._last_route = None
                self._away = False
                self._paused = True
            self._publish(live.sample_snapshot(now, None, None, True, self._threshold()))
            return
        self._paused = False
        if self._ticks % REFRESH_EVERY == 0:
            self._builder.matcher.refresh()
        sample = self._sample_with_route_check(now)
        match = (self._builder.matcher.match(sample) if self._pending else self._builder.add(sample))
        target = match
        if sample and match and match.kind == "idle":
            target = self._builder.matcher.identify(sample)
        snap = live.sample_snapshot(now, sample, target, False, self._threshold())
        snap["kind"] = match.kind if match else None
        snap["since"] = self._builder.started_at if match else None
        self._publish(snap)
        self._ticks += 1
        if self._ticks % CHECKPOINT_EVERY == 0:
            self._builder.checkpoint()

    def _threshold(self) -> float:
        return self._builder.matcher.idle_threshold_s

    def close(self, now: int) -> None:
        self._builder.flush(now)


class CollectorWorker:
    def __init__(self, collectors: collect.CollectorSet, publish: Publish | None = None,
                 started_at: int | None = None) -> None:
        self._cs = collectors
        self._paused = False
        self._publish = publish or live.publish_collect
        self._stats = live.CollectorStats(store.now_ms() if started_at is None else started_at)

    def tick(self, paused: bool, now: int) -> None:
        if paused or self._paused:  # while paused, and once more on the first tick after
            self._cs.skip_pending()
        self._paused = paused
        if not paused:
            result = self._cs.run_once(now)
            if isinstance(result, collect.PollResult):
                self._stats.record(now, result)
        self._publish(self._stats.snapshot(now, paused))

    def close(self, now: int) -> None:
        pass


class RulesWorker:
    """Runs the rule engine and publishes its state for the API."""

    def __init__(self, conn: sqlite3.Connection, hub: StateHub) -> None:
        self._engine = Engine(conn)
        self._hub = hub

    def tick(self, paused: bool, now: int) -> None:
        current = live.current_visit(now, paused)
        state = self._engine.tick(now, current_visit=current, paused=paused)
        state["paused"] = paused
        self._hub.publish(state, self._engine.recent_triggers())

    def close(self, now: int) -> None:
        pass


def run_loop(factory: Callable[[sqlite3.Connection], Worker], db: Path, interval_s: float,
             stop: threading.Event, clock: Callable[[], int] = store.now_ms,
             is_paused: Callable[[], bool] = paths.is_paused) -> None:
    """Open a connection for this thread and tick the worker until `stop` is set."""
    name = threading.current_thread().name
    conn = store.connect(db)
    try:
        try:
            worker = factory(conn)
        except Exception as exc:  # noqa: BLE001 - keep the rest of attnd alive
            log.error("%s could not start: %s", name, type(exc).__name__)
            return
        while not stop.is_set():
            began = time.monotonic()
            try:
                worker.tick(is_paused(), clock())
            except Exception as exc:  # noqa: BLE001 - one bad tick must not end the loop
                log.warning("%s tick failed: %s", name, type(exc).__name__)
            stop.wait(max(0.0, interval_s - (time.monotonic() - began)))
        try:
            worker.close(clock())
        except Exception as exc:  # noqa: BLE001
            log.warning("%s close failed: %s", name, type(exc).__name__)
    finally:
        conn.close()


# ---------------------------------------------------------------- process

def default_sampler() -> Sampler:  # pragma: no cover - needs a real desktop
    from attn import foreground
    return foreground.Win32Sampler()


def wait_for_stop(db: Path, stop: threading.Event) -> None:
    """Main thread: block until `attn teardown` asks attnd to stop, or `stop` is set."""
    while not stop.is_set():
        if control.take_stop_request():
            log.info("stop requested")
            return
        stop.wait(STOP_POLL_S)


def run_api(hub: StateHub, db: Path, stop: threading.Event) -> None:
    """attn-api thread. A port already in use is logged; attnd keeps collecting."""
    from attn.api import server
    try:
        srv = server.ApiServer(server.Api(hub, db), stop=stop)
    except OSError as exc:
        log.error("api could not start: %s", type(exc).__name__)
        return
    log.info("api listening on 127.0.0.1:%s", srv.port)
    watcher = threading.Thread(target=lambda: (stop.wait(), srv.shutdown()), daemon=True,
                               name="attn-api-stop")
    watcher.start()
    srv.serve()


def main(argv: list[str] | None = None, *,
         wait: Callable[[Path, threading.Event], None] | None = None,
         sampler_factory: Callable[[], Sampler] | None = None,
         collectors_factory: Callable[[sqlite3.Connection], collect.CollectorSet] | None = None) -> int:
    lock = InstanceLock(lock_path())
    if not lock.acquire():
        log.info("attnd is already running")
        return EXIT_ALREADY_RUNNING
    try:
        control.clear_stop_request()  # left over from a teardown that had to kill us
        _write_pid()
        db = paths.db_path()
        store.connect(db).close()  # create / migrate once, before any thread opens it
        make_sampler = sampler_factory or default_sampler
        make_collectors = collectors_factory or collect.CollectorSet
        stop = threading.Event()
        hub = StateHub()
        workers = [
            threading.Thread(target=run_loop, name="attn-sampler", daemon=True,
                             args=(lambda c: SamplerWorker(c, make_sampler()), db, SAMPLE_INTERVAL_S, stop)),
            threading.Thread(target=run_loop, name="attn-collect", daemon=True,
                             args=(lambda c: CollectorWorker(make_collectors(c)), db, COLLECT_INTERVAL_S,
                                   stop)),
            threading.Thread(target=run_loop, name="attn-rules", daemon=True,
                             args=(lambda c: RulesWorker(c, hub), db, RULES_INTERVAL_S, stop)),
            threading.Thread(target=run_api, name="attn-api", daemon=True, args=(hub, db, stop)),
        ]
        for t in workers:
            t.start()
        log.info("attnd started")
        try:
            (wait or wait_for_stop)(db, stop)
        finally:
            stop.set()
            for t in workers:
                t.join(JOIN_TIMEOUT_S)
            log.info("attnd stopped")
        return 0
    finally:
        pid_path().unlink(missing_ok=True)
        lock.release()


def _write_pid() -> None:
    """A leftover pid (crash) is removed first, so teardown never kills an unrelated process."""
    try:
        pid_path().unlink(missing_ok=True)
        pid_path().write_text(str(os.getpid()), encoding="utf-8")
    except OSError as exc:  # pragma: no cover - only teardown's fallback needs it
        log.warning("pid file not written: %s", type(exc).__name__)


def _setup_logging() -> None:  # pragma: no cover
    home = paths.attn_home()
    home.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(home / "attnd.log", maxBytes=LOG_MAX_BYTES,
                                                   backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def entry() -> None:  # pragma: no cover - `attnd` gui-script and `pythonw -m attn.daemon`
    _setup_logging()
    sys.exit(main())


if __name__ == "__main__":  # pragma: no cover
    entry()
