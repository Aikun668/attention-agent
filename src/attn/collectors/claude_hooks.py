"""Read the attn-hook inbox (<ATTN_HOME>/inbox/claude_hooks.jsonl)."""
from __future__ import annotations

import json
import logging
import sqlite3

from attn import paths
from attn.collectors.base import LineReader
from attn.ingest import Ingest
from attn.text import count_chars

log = logging.getLogger(__name__)

SOURCE = "claude_hooks"
TOOL = "claude"
# Notification types that mean Claude is stopped until the user answers (idle_prompt
# only says the finished answer has been sitting there for a while)
WAIT_NOTIFICATIONS = frozenset({"permission_prompt", "elicitation_dialog"})


class ClaudeHookCollector:
    def __init__(self, conn: sqlite3.Connection, ingest: Ingest) -> None:
        self._ingest = ingest
        self._reader = LineReader(conn, SOURCE)

    def poll(self) -> int:
        """Apply new inbox lines. Returns the number of events applied."""
        applied = 0
        for line in self._reader.read(paths.claude_inbox()):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and self._apply(event):
                applied += 1
        return applied

    def _apply(self, e: dict) -> bool:
        name, sid, ts = e.get("hook_event_name"), e.get("session_id"), e.get("ts")
        if not isinstance(name, str) or not isinstance(sid, str) or not sid \
                or not isinstance(ts, int):
            return False
        cwd = e.get("cwd") if isinstance(e.get("cwd"), str) else None
        ext = e.get("prompt_id") if isinstance(e.get("prompt_id"), str) else None
        ing = self._ingest
        if name == "UserPromptSubmit":
            ing.prompt(TOOL, sid, ts, ext_id=ext, cwd=cwd)
            prompt = e.get("prompt")
            if isinstance(prompt, str):
                chars = e.get("prompt_chars")
                if not isinstance(chars, int) or isinstance(chars, bool):
                    chars = count_chars(prompt)
                ing.user_message(TOOL, sid, ts, prompt, chars, ext_id=ext)
        elif name == "Stop":
            ing.turn_end(TOOL, sid, ts, "complete", ext_id=ext)
            out = e.get("output_chars")
            if isinstance(out, int) and not isinstance(out, bool):
                ing.record_output(sid, ts, out, ext_id=ext, mode="set")
        elif name == "SessionEnd":
            ing.session_end(TOOL, sid, ts)
        elif name == "Notification" and e.get("notification_type") in WAIT_NOTIFICATIONS:
            ing.touch(TOOL, sid, ts, cwd=cwd)
            ing.wait_start(TOOL, sid, ts)
        else:  # SessionStart, Notification, anything else: the session is alive
            ing.touch(TOOL, sid, ts, cwd=cwd)
        return True
