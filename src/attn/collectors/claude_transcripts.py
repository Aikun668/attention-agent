"""Read Claude Code transcripts (~/.claude/projects/*/<session>.jsonl) for metadata.

Only three kinds of records are used (技术方案 7):
  - ai-title                          -> session title
  - user records written by a human   -> prompt time (fills gaps when a hook was missed)
  - interrupt markers / turn_duration -> turn end
  - tool results (user records with toolUseResult) -> the agent is working again
    after a permission prompt (only the time is used)

A cheap byte prefilter skips every other line before JSON decoding, and only
type / origin / promptSource / isMeta / isSidechain / timestamp / ids are read
from a record. `message` (the conversation text) is never looked at.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path

from attn.collectors.base import LineReader, iso_to_ms
from attn.ingest import Ingest

log = logging.getLogger(__name__)

SOURCE = "claude_transcripts"
TOOL = "claude"
# a line is decoded only if it contains one of these (compact and spaced JSON)
MARKERS = tuple(f'"{k}":{sp}"{v}"' for k, v in (("type", "user"), ("type", "ai-title"),
                                                  ("subtype", "turn_duration"))
                for sp in ("", " "))
_TITLE_MARKERS = (b'"type":"ai-title"', b'"type": "ai-title"')
# fields of a user record that mark it as not typed by the user
NON_HUMAN_FLAGS = ("toolUseResult", "sourceToolUseID", "isCompactSummary", "isMeta", "isSidechain")


def default_projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def _meta_only(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # object_pairs_hook: drop the conversation payload while decoding
    return {k: v for k, v in pairs if k not in ("message", "content", "toolUseResult")} | (
        {"toolUseResult": True} if any(k == "toolUseResult" for k, _ in pairs) else {})


def classify_user(rec: dict) -> str | None:
    """'prompt', 'queued', 'interrupt' or None (not a user message)."""
    if "interruptedMessageId" in rec:
        return "interrupt"
    if any(rec.get(flag) for flag in NON_HUMAN_FLAGS):
        return None
    origin = rec.get("origin")
    if isinstance(origin, dict):
        if origin.get("kind") != "human":
            return None
        return "queued" if rec.get("promptSource") == "queued" else "prompt"
    # older Claude Code versions: no origin; a plain user record with a promptId is a prompt
    return "prompt" if rec.get("promptId") else None


class ClaudeTranscriptCollector:
    def __init__(self, conn: sqlite3.Connection, ingest: Ingest,
                 projects_dir: Path | None = None, backfill: bool = False,
                 history_cutoff: float | None = None) -> None:
        self._ingest = ingest
        self._reader = LineReader(conn, SOURCE)
        self._dir = projects_dir or default_projects_dir()
        self._backfill = backfill
        # without backfill, files last written before this moment are history:
        # only their title is picked up. Files written later are read in full.
        self._cutoff = time.time() if history_cutoff is None else history_cutoff

    def _files(self) -> list[Path]:
        if not self._dir.is_dir():
            return []
        # top-level session files only; <session>/subagents/*.jsonl are sidechains
        return [p for p in self._dir.glob("*/*.jsonl") if p.is_file()]

    def poll(self) -> int:
        applied = 0
        for path in self._files():
            if not self._reader.has_new_data(path):
                continue
            if self._reader.offset(path) is None and not self._backfill and self._is_history(path):
                applied += self._titles_only(path)
                self._reader.skip_to_end(path)
                continue
            for line in self._reader.read(path, markers=MARKERS):
                applied += self._apply_line(line, path)
        return applied

    def skip_pending(self) -> int:
        """Treat everything written so far as read, without reading it (pause)."""
        return self._reader.skip_all(self._files())

    def _is_history(self, path: Path) -> bool:
        try:
            return path.stat().st_mtime < self._cutoff
        except OSError:
            return True

    def _titles_only(self, path: Path) -> int:
        """For sessions that existed before attn started: pick up the latest title."""
        title = None
        try:
            with open(path, "rb") as fh:
                for raw in fh:
                    if any(m in raw for m in _TITLE_MARKERS):
                        rec = self._decode(raw.decode("utf-8", errors="replace"))
                        if rec and isinstance(rec.get("aiTitle"), str):
                            title = rec["aiTitle"]
        except OSError:
            return 0
        if title is None:
            return 0
        self._ingest.touch(TOOL, path.stem, self._mtime_ms(path), title=title)
        return 1

    @staticmethod
    def _mtime_ms(path: Path) -> int:
        try:
            return int(path.stat().st_mtime * 1000)
        except OSError:
            return 0

    @staticmethod
    def _decode(line: str) -> dict | None:
        try:
            rec = json.loads(line, object_pairs_hook=_meta_only)
        except ValueError:
            return None
        return rec if isinstance(rec, dict) else None

    def _apply_line(self, line: str, path: Path) -> int:
        rec = self._decode(line)
        if rec is None:
            return 0
        sid = rec.get("sessionId") if isinstance(rec.get("sessionId"), str) else path.stem
        kind = rec.get("type")
        ing = self._ingest
        if kind == "ai-title":
            title = rec.get("aiTitle")
            if isinstance(title, str) and title:
                ing.touch(TOOL, sid, self._mtime_ms(path), title=title)
                return 1
            return 0
        ts = iso_to_ms(rec.get("timestamp"))
        if ts is None or rec.get("isSidechain"):
            return 0
        cwd = rec.get("cwd") if isinstance(rec.get("cwd"), str) else None
        if kind == "system" and rec.get("subtype") == "turn_duration":
            ing.turn_end(TOOL, sid, ts, "complete")
            return 1
        if kind != "user":
            return 0
        if rec.get("toolUseResult"):
            return int(ing.resumed(sid, ts))
        cls = classify_user(rec)
        ext = rec.get("promptId") if isinstance(rec.get("promptId"), str) else None
        if cls == "prompt":
            ing.prompt(TOOL, sid, ts, ext_id=ext, cwd=cwd)
        elif cls == "queued":
            ing.prompt(TOOL, sid, ts, ext_id=ext, cwd=cwd, only_if_idle=True)
        elif cls == "interrupt":
            ing.turn_end(TOOL, sid, ts, "interrupted")
        else:
            return 0
        return 1
