"""Rule thresholds. Initial values; tune them with real data.

Override any of them in <ATTN_HOME>/config.json under "rules", e.g.
{"rules": {"read_chars_per_s": 12, "lines_scattered": 4}}. Unknown keys and values
of the wrong type are ignored. The engine reloads the file every few seconds, so a
change needs no restart.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace

from attn import config as app_config

KEY = "rules"


@dataclass(frozen=True)
class RulesConfig:
    tick_s: float = 2.0
    # active lines
    active_window_s: int = 15 * 60
    # reading speed, used by 轮流发不看 to tell whether the user actually read an answer
    read_chars_per_s: float = 15.0
    # 轮流发不看
    rr_window_s: int = 10 * 60
    rr_min_unread: int = 3             # replies sent without reading the previous output
    rr_min_sessions: int = 2           # spread over at least this many sessions
    rr_dwell_ratio: float = 0.5        # time on the session < expected reading time × ratio
    # 对话太多 / capsule colour
    lines_scattered: int = 3
    lines_overload: int = 5
    # alerts
    cooldown_s: int = 10 * 60


DEFAULT = RulesConfig()


def _coerce(default: object, value: object) -> object | None:
    if isinstance(value, bool):
        return None
    if isinstance(default, bool):
        return None
    if isinstance(default, int):
        return value if isinstance(value, int) and value >= 0 else None
    if isinstance(default, float):
        return float(value) if isinstance(value, (int, float)) and value > 0 else None
    return None


def from_dict(data: object) -> RulesConfig:
    if not isinstance(data, dict):
        return DEFAULT
    changes = {}
    for f in fields(RulesConfig):
        if f.name in data:
            v = _coerce(getattr(DEFAULT, f.name), data[f.name])
            if v is not None:
                changes[f.name] = v
    return replace(DEFAULT, **changes)


def load() -> RulesConfig:
    return from_dict(app_config.load().get(KEY))


def as_dict(cfg: RulesConfig) -> dict:
    return {f.name: getattr(cfg, f.name) for f in fields(RulesConfig)}
