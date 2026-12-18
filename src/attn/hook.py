"""attn-hook: the Claude Code command hook (技术方案第 3、7 节).

Reads the hook payload from stdin, keeps only whitelisted metadata fields, adds
a local timestamp and appends one JSON line to <ATTN_HOME>/inbox/claude_hooks.jsonl.

Text (CLAUDE.md 隐私红线):
  - UserPromptSubmit: the user's own `prompt` is kept (cut to MAX_PROMPT_CHARS) with
    its full length in `prompt_chars`.
  - Stop: `last_assistant_message` becomes `output_chars`; the text is never written.
  - Everything else (message, tool_input, ...) is dropped while decoding.
Always exits 0 and never prints, so it can never block or alter Claude Code.

Deliberately imports only the standard library and attn.paths: it runs on every
prompt and must start fast.
"""
from __future__ import annotations

import json
import os
import sys
import time

from attn import paths
from attn.text import count_chars

KEEP = frozenset({
    "hook_event_name", "session_id", "cwd", "transcript_path", "source", "reason",
    "prompt_id", "notification_type", "permission_mode",
})
TEXT_IN = frozenset({"prompt", "last_assistant_message"})  # read, then converted by _filter
MAX_VALUE_LEN = 1024
MAX_PROMPT_CHARS = 20_000
# hard cap on what is read from stdin; a pasted prompt can be several MB
MAX_STDIN_BYTES = 64 * 1024 * 1024


def _keep_only(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # object_pairs_hook: every object (top level and nested) keeps only whitelisted
    # keys, so conversation text is discarded while decoding
    return {k: v for k, v in pairs if k in KEEP or k in TEXT_IN}


def _filter(payload: dict) -> dict | None:
    if not isinstance(payload.get("hook_event_name"), str):
        return None
    out = {k: v[:MAX_VALUE_LEN] for k, v in payload.items()
           if k in KEEP and isinstance(v, str)}
    event = payload["hook_event_name"]
    prompt = payload.get("prompt")
    if event == "UserPromptSubmit" and isinstance(prompt, str):
        out["prompt"] = prompt[:MAX_PROMPT_CHARS]
        out["prompt_chars"] = count_chars(prompt)
    reply = payload.get("last_assistant_message")
    if event == "Stop" and isinstance(reply, str):
        out["output_chars"] = count_chars(reply)
    out["ts"] = int(time.time() * 1000)
    return out


def _append(line: str) -> None:
    inbox = paths.claude_inbox()
    inbox.parent.mkdir(parents=True, exist_ok=True)
    # one write() of a short line in append mode: concurrent hooks don't interleave
    fd = os.open(inbox, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def main(argv: list[str] | None = None) -> int:
    if paths.is_paused():
        return 0
    # Claude Code writes UTF-8; never rely on the console code page (cp936 on many
    # Chinese Windows installs would garble or reject non-ASCII paths)
    data = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    if len(data) > MAX_STDIN_BYTES:
        return 0
    try:
        payload = json.loads(data.decode("utf-8", errors="replace"), object_pairs_hook=_keep_only) \
            if data.strip() else None
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    record = _filter(payload)
    if record is None:
        return 0
    try:
        _append(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return 0


def entry() -> None:
    """Console-script entry point: swallow every error, always exit 0."""
    try:
        main(sys.argv[1:])
    except BaseException:  # noqa: BLE001 - a hook must never fail Claude Code
        pass
    sys.exit(0)


if __name__ == "__main__":
    entry()
