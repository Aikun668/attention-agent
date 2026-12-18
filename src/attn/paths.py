"""Filesystem locations. Kept free of heavy imports because attn-hook loads it."""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR_NAME = "AttentionAgent"


def attn_home() -> Path:
    """`ATTN_HOME`, else %LOCALAPPDATA%\\AttentionAgent."""
    env = os.environ.get("ATTN_HOME")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_DIR_NAME


def db_path() -> Path:
    env = os.environ.get("ATTN_DB")
    return Path(env) if env else attn_home() / "attn.db"


def claude_inbox() -> Path:
    return attn_home() / "inbox" / "claude_hooks.jsonl"


def paused_flag() -> Path:
    return attn_home() / "paused"


def stop_request_flag() -> Path:
    """Written by `attn teardown`; attnd's UI loop sees it and shuts down."""
    return attn_home() / "stop-request"


def is_paused() -> bool:
    return paused_flag().exists()
