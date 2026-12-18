"""Install / remove the attn-hook entries in Claude Code settings (技术方案 8).

Every entry we add carries MARKER in its command line, so uninstall removes only
our own entries. Existing hooks are never changed. The file is backed up before
any write and replaced atomically; a settings file we cannot parse is left alone.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "Notification")
MARKER = "--attn-agent-hook"


class SettingsError(Exception):
    """settings.json exists but is not in a shape we can safely edit."""


@dataclass(frozen=True)
class InstallResult:
    added: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    backup: Path | None = None


@dataclass(frozen=True)
class UninstallResult:
    removed: int = 0
    backup: Path | None = None


def default_settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def default_hook_exe() -> Path:
    """attn-hook next to the running interpreter (the project venv), else on PATH."""
    name = "attn-hook.exe" if os.name == "nt" else "attn-hook"
    beside = Path(sys.executable).parent / name
    if beside.exists():
        return beside
    found = shutil.which("attn-hook")
    return Path(found) if found else beside


def hook_command(exe: Path) -> str:
    return f'"{exe.as_posix()}" {MARKER}'


def is_ours(handler: object) -> bool:
    return (isinstance(handler, dict) and isinstance(handler.get("command"), str)
            and MARKER in handler["command"])


# ---------------------------------------------------------------- file io

def _load(path: Path) -> tuple[dict, bool]:
    """(settings, existed). Raises SettingsError for anything we should not touch."""
    if not path.exists():
        return {}, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path} 不是有效的 JSON") from exc
    if not isinstance(data, dict):
        raise SettingsError(f"{path} 顶层不是对象")
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise SettingsError(f"{path} 的 hooks 不是对象")
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            raise SettingsError(f"{path} 的 hooks.{event} 不是列表")
    return data, True


def _backup(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.name}.attn-backup-{stamp}")
    n = 1
    while target.exists():
        target = path.with_name(f"{path.name}.attn-backup-{stamp}-{n}")
        n += 1
    shutil.copy2(path, target)
    return target


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- edit

def _handlers(group: object) -> list:
    if isinstance(group, dict) and isinstance(group.get("hooks"), list):
        return group["hooks"]
    return []


def install(settings: Path | None = None, exe: Path | None = None) -> InstallResult:
    path = settings or default_settings_path()
    data, existed = _load(path)
    command = hook_command(exe or default_hook_exe())
    hooks = dict(data.get("hooks", {}))
    added, already = [], []
    for event in EVENTS:
        groups = list(hooks.get(event, []))
        if any(is_ours(h) for g in groups for h in _handlers(g)):
            already.append(event)
            continue
        groups.append({"hooks": [{"type": "command", "command": command}]})
        hooks[event] = groups
        added.append(event)
    if not added:
        return InstallResult(added, already, None)
    backup = _backup(path) if existed else None
    _write(path, {**data, "hooks": hooks})
    return InstallResult(added, already, backup)


def _strip_group(group: object) -> tuple[object | None, int]:
    """(group without our handlers or None if nothing is left, handlers removed)."""
    handlers = _handlers(group)
    kept = [h for h in handlers if not is_ours(h)]
    removed = len(handlers) - len(kept)
    if not removed:
        return group, 0
    if not kept:
        return None, removed
    return {**group, "hooks": kept}, removed


def uninstall(settings: Path | None = None) -> UninstallResult:
    path = settings or default_settings_path()
    data, existed = _load(path)
    if not existed:
        return UninstallResult()
    hooks: dict = {}
    removed = 0
    for event, groups in data.get("hooks", {}).items():
        kept_groups = []
        event_removed = 0
        for g in groups:
            new, n = _strip_group(g)
            event_removed += n
            if new is not None:
                kept_groups.append(new)
        removed += event_removed
        if kept_groups or not event_removed:
            hooks[event] = kept_groups
    if not removed:
        return UninstallResult()
    backup = _backup(path)
    new_data = {k: v for k, v in data.items() if k != "hooks"}
    if hooks:
        new_data = {**data, "hooks": hooks}
    _write(path, new_data)
    return UninstallResult(removed, backup)
