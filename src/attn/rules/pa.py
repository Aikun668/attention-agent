"""PA v0: count verified user sends, not window focus or inferred reading."""

from __future__ import annotations

from dataclasses import dataclass

from attn.rules.signals import Msg

WINDOW_MINUTES = 5
WINDOW_MS = WINDOW_MINUTES * 60_000
MIN_SESSIONS = 3
MIN_SWITCHES = 4
COOLDOWN_MS = 10 * 60_000
ALERT_LIFETIME_MS = 10_000


@dataclass
class PersonalAttention:
    """One transient hint per rising edge; keep legacy alerts independent."""

    qualifying: bool | None = None
    last_shown: int | None = None
    alert: dict[str, int] | None = None

    def tick(self, sends: list[Msg], now: int, muted_until: int | None) -> dict[str, int] | None:
        recent = sorted((m for m in sends if now - WINDOW_MS <= m.ts <= now),
                        key=lambda m: (m.ts, m.id))
        sessions = len({m.session_id for m in recent})
        switches = sum(a.session_id != b.session_id for a, b in zip(recent, recent[1:]))
        qualifies = sessions >= MIN_SESSIONS and switches >= MIN_SWITCHES
        entered = qualifies and self.qualifying is False
        self.qualifying = qualifies
        muted = muted_until is not None and muted_until > now
        if muted or (self.alert is not None and now >= self.alert["expires_at"]):
            self.alert = None
        if entered and not muted and (self.last_shown is None or now - self.last_shown >= COOLDOWN_MS):
            self.last_shown = now
            self.alert = {"id": recent[-1].id, "ts": now, "expires_at": now + ALERT_LIFETIME_MS,
                          "sessions": sessions, "switches": switches, "window_minutes": WINDOW_MINUTES}
        return self.alert
