"""Start attnd at login (技术方案 8): a shortcut in the user's Startup folder that
runs `pythonw -m attn.daemon` (no console window).

The .lnk is written through the Windows Script Host COM object from an inline
PowerShell command; paths travel in environment variables, never in the command
text, so quoting and non-ASCII paths are not an issue. No execution policy
change is needed for -Command.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

SHORTCUT_NAME = "Attention Agent.lnk"
DAEMON_ARGS = "-m attn.daemon"
_PS_SCRIPT = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:ATTN_LNK); "
    "$s.TargetPath = $env:ATTN_TARGET; $s.Arguments = $env:ATTN_ARGS; "
    "$s.WorkingDirectory = $env:ATTN_WORKDIR; $s.Description = 'Attention Agent'; $s.Save()"
)

Runner = Callable[[dict[str, str]], None]


class AutostartError(Exception):
    pass


def startup_dir() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def shortcut_path(startup: Path | None = None) -> Path:
    return (startup or startup_dir()) / SHORTCUT_NAME


def pythonw() -> Path:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def _powershell(env: dict[str, str]) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT],
                             env={**os.environ, **env}, capture_output=True, timeout=60,
                             creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AutostartError(f"无法运行 PowerShell：{type(exc).__name__}") from exc
    if res.returncode != 0:
        raise AutostartError(f"创建快捷方式失败（退出码 {res.returncode}）")


def enable(startup: Path | None = None, runner: Runner | None = None) -> Path:
    lnk = shortcut_path(startup)
    lnk.parent.mkdir(parents=True, exist_ok=True)
    target = pythonw()
    env = {"ATTN_LNK": str(lnk), "ATTN_TARGET": str(target), "ATTN_ARGS": DAEMON_ARGS,
           "ATTN_WORKDIR": str(target.parent)}
    (runner or _powershell)(env)
    if not lnk.exists():
        raise AutostartError(f"快捷方式没有生成：{lnk}")
    return lnk


def disable(startup: Path | None = None) -> bool:
    lnk = shortcut_path(startup)
    if not lnk.exists():
        return False
    lnk.unlink()
    return True


def is_enabled(startup: Path | None = None) -> bool:
    return shortcut_path(startup).exists()
