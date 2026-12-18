"""Live snapshots for the 实时状态 window and `attn status` (fast iteration).

Each attnd worker thread overwrites one small JSON file under <ATTN_HOME>/live/:

  sample.json   sampler, every second: the last foreground sample and what it matched
  collect.json  collector, every poll: per source the last poll time, the last time it
                read new events, and how many it read since attnd started

Files are replaced atomically (temp file + os.replace) and never appended, so they
only hold the latest state. A failed write is ignored: the status window is a
development aid and must never disturb collection.

Privacy: the window title is kept only for the apps the matcher reads titles from
(terminal, editor, Codex), cut to TITLE_MAX characters. For any other app only the
process name is written.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from attn import foreground, paths
from attn.collect import PollResult
from attn.foreground import Sample
from attn.segments import Match

log = logging.getLogger(__name__)

TITLE_MAX = 40
SOURCES = ("hooks", "transcripts", "codex", "git")


def live_dir() -> Path:
    return paths.attn_home() / "live"


def sample_file() -> Path:
    return live_dir() / "sample.json"


def collect_file() -> Path:
    return live_dir() / "collect.json"


def short_title(app: str, title: str | None) -> str | None:
    if foreground.app_kind(app) == "other":
        return None
    t = (title or "").strip()
    if not t:
        return None
    return t if len(t) <= TITLE_MAX else t[: TITLE_MAX - 1] + "…"


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log.debug("live snapshot not written: %s", type(exc).__name__)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:  # pragma: no cover
            pass


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- sampler

def sample_snapshot(ts: int, sample: Sample | None, match: Match | None, paused: bool,
                    idle_threshold_s: float) -> dict:
    return {
        "ts": ts,
        "paused": paused,
        "app": sample.app if sample else None,
        "title": short_title(sample.app, sample.title) if sample else None,
        "idle_s": sample.idle_s if sample else None,
        "kind": match.kind if match else None,
        "session_id": match.session_id if match else None,
        "project_id": match.project_id if match else None,
        "match_level": match.match_level if match else None,
        "idle_threshold_s": idle_threshold_s,
    }


def publish_sample(snapshot: dict) -> None:
    _write(sample_file(), snapshot)


def read_sample() -> dict | None:
    return _read(sample_file())


# ---------------------------------------------------------------- collector

class CollectorStats:
    """Per-source counters kept by the collector thread since attnd started."""

    def __init__(self, started_at: int) -> None:
        self._started_at = started_at
        self._sources = {s: {"last_poll_at": None, "last_event_at": None, "events": 0}
                         for s in SOURCES}

    def record(self, now: int, result: PollResult) -> None:
        for name in SOURCES:
            n = getattr(result, name)
            src = self._sources[name]
            src["last_poll_at"] = now
            if n:
                src["last_event_at"] = now
                src["events"] += n

    def snapshot(self, now: int, paused: bool) -> dict:
        return {"ts": now, "started_at": self._started_at, "paused": paused,
                "sources": {k: dict(v) for k, v in self._sources.items()}}


def publish_collect(snapshot: dict) -> None:
    _write(collect_file(), snapshot)


def read_collect() -> dict | None:
    return _read(collect_file())
