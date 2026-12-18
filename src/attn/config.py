"""Settings a developer may change while attnd runs (fast iteration, 06_快速验收清单).

<ATTN_HOME>/config.json, e.g. {"idle_threshold_s": 30}. The environment variable
ATTN_IDLE_S wins over the file. attnd re-reads the threshold on every
Matcher.refresh() (every few seconds), so `attn idle 30` needs no restart.
Invalid values are ignored and the default applies.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from attn import paths

DEFAULT_IDLE_S = 300
MIN_IDLE_S = 10
MAX_IDLE_S = 3600
ENV_IDLE = "ATTN_IDLE_S"
IDLE_KEY = "idle_threshold_s"


def config_path() -> Path:
    return paths.attn_home() / "config.json"


def load() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _valid(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        if not value.strip().isdigit():
            return None
        value = int(value)
    if not isinstance(value, int):
        return None
    return value if MIN_IDLE_S <= value <= MAX_IDLE_S else None


def _from_env() -> int | None:
    return _valid(os.environ.get(ENV_IDLE, ""))


def idle_threshold_s() -> int:
    """Seconds without keyboard/mouse input after which a sample counts as idle."""
    env = _from_env()
    if env is not None:
        return env
    from_file = _valid(load().get(IDLE_KEY))
    return from_file if from_file is not None else DEFAULT_IDLE_S


def idle_source() -> str:
    """Where the threshold comes from: env | file | default."""
    if _from_env() is not None:
        return "env"
    return "file" if _valid(load().get(IDLE_KEY)) is not None else "default"


def set_idle_threshold(seconds: int | None) -> None:
    """Store a threshold in config.json; None removes it (back to the default)."""
    if seconds is not None and _valid(seconds) is None:
        raise ValueError(f"闲置阈值应在 {MIN_IDLE_S}–{MAX_IDLE_S} 秒之间：{seconds}")
    data = {k: v for k, v in load().items() if k != IDLE_KEY}
    if seconds is not None:
        data[IDLE_KEY] = seconds
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
