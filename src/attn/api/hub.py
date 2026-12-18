"""Latest engine state shared between the rules thread and the API threads."""
from __future__ import annotations

import copy
import threading


class StateHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict | None = None
        self._triggers: list[dict] = []

    def publish(self, state: dict, triggers: list[dict] | None = None) -> None:
        with self._lock:
            self._state = state
            if triggers is not None:
                self._triggers = triggers

    def state(self) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._state)

    def triggers(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._triggers)
