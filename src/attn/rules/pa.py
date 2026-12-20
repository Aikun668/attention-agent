"""Count confirmed conversation switches, never inferred reads or running tasks."""

from __future__ import annotations

from dataclasses import dataclass

from attn.rules.signals import Msg, Seg

WINDOW_MINUTES = 5
WINDOW_MS = WINDOW_MINUTES * 60_000
MIN_SEND_SESSIONS = 3
WARM_SWITCHES = 3
MIN_SWITCHES = 4
COOLDOWN_MS = 10 * 60_000
ALERT_LIFETIME_MS = 10_000


def _switches(ids: list[str]) -> int:
    return sum(a != b for a, b in zip(ids, ids[1:]))


@dataclass
class PersonalAttention:
    """One transient hint per rising edge; keep legacy alerts independent."""

    qualifying: bool | None = None
    warm: bool = False
    last_shown: int | None = None
    alert: dict[str, int] | None = None

    def tick(self, sends: list[Msg], visits: list[Seg], now: int, muted_until: int | None,
             paused: bool) -> dict[str, int] | None:
        start = now - WINDOW_MS
        # A checkpoint and the live sample may describe the same open visit.
        # Adjacent repeats, including a return from another app, count only once.
        focus = sorted((s.started_at, s.session_id) for s in visits
                       if s.session_id and s.ended_at > start and s.started_at <= now)
        ids = [sid for _, sid in focus]
        switches = _switches(ids)
        event_id = focus[-1][0] if focus else 0

        # Keep the existing send signal for clients without reliable foreground
        # identification. Never add the same switch from two sources.
        recent = sorted((m for m in sends if start <= m.ts <= now),
                        key=lambda m: (m.ts, m.id))
        sent = [m.session_id for m in recent]
        sent_switches = _switches(sent)
        if len(set(sent)) >= MIN_SEND_SESSIONS and sent_switches > switches:
            ids, switches, event_id = sent, sent_switches, recent[-1].id

        self.warm = not paused and switches >= WARM_SWITCHES
        qualifies = switches >= MIN_SWITCHES
        entered = qualifies and self.qualifying is False
        self.qualifying = qualifies
        muted = paused or (muted_until is not None and muted_until > now)
        if muted or (self.alert is not None and now >= self.alert["expires_at"]):
            self.alert = None
        if entered and not muted and (self.last_shown is None or now - self.last_shown >= COOLDOWN_MS):
            self.last_shown = now
            self.alert = {"id": event_id, "ts": now, "expires_at": now + ALERT_LIFETIME_MS,
                          "sessions": len(set(ids)), "switches": switches, "window_minutes": WINDOW_MINUTES}
        return self.alert
