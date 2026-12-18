"""One-click setup and teardown (`attn setup` / `attn teardown`, 安装.cmd / 卸载.cmd).

setup, in order:
  1. install the Claude Code hooks (backup first, existing entries untouched)
  2. import history projects, unless an import already ran (any imported project)
  3. turn on start at login
  4. start attnd in the background with pythonw, unless it is already running
A broken settings.json stops setup before anything else changes; a failing
autostart is reported and setup goes on.

teardown, in order: stop attnd, autostart off, uninstall the hooks. The data stays.
attnd is stopped through the stop-request flag that its UI loop polls; if it is
still running after STOP_WAIT_S, the process in attnd.pid is ended.

Every side effect (process launch, running check, kill, sleep, autostart runner)
can be replaced through Options, so tests never touch the real machine.
"""
from __future__ import annotations

import sqlite3
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from attn import autostart, control, daemon, importer, install, paths

START_WAIT_S = 5.0
STOP_WAIT_S = 10.0
KILL_WAIT_S = 3.0
POLL_S = 0.25


@dataclass(frozen=True)
class Options:
    settings: Path | None = None  # Claude Code settings.json
    startup: Path | None = None  # Startup folder for the autostart shortcut
    home: Path | None = None  # user directory the history import reads
    autostart_runner: autostart.Runner | None = None
    launch: Callable[[], None] | None = None
    is_running: Callable[[], bool] | None = None
    kill: Callable[[int], bool] | None = None
    sleep: Callable[[float], None] | None = None


# ---------------------------------------------------------------- process helpers

def attnd_running() -> bool:
    """attnd holds its instance lock for its whole life: if we can take it, none runs."""
    lock = daemon.InstanceLock(daemon.lock_path())
    if lock.acquire():
        lock.release()
        return False
    return True


def launch_attnd() -> None:  # pragma: no cover - starts a real process
    exe = autostart.pythonw()
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(exe), "-m", "attn.daemon"], cwd=str(exe.parent), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                     creationflags=flags)


def kill_pid(pid: int) -> bool:  # pragma: no cover - ends a real process
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=30,
                             creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def _read_pid() -> int | None:
    try:
        text = daemon.pid_path().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def _wait(opts: Options, seconds: float, done: Callable[[], bool]) -> bool:
    sleep = opts.sleep or time.sleep
    for _ in range(int(seconds / POLL_S)):
        if done():
            return True
        sleep(POLL_S)
    return done()


def already_imported(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM projects WHERE source = 'imported' LIMIT 1").fetchone() is not None


# ---------------------------------------------------------------- setup

def _install_line(res: install.InstallResult) -> str:
    backup = f"（备份：{res.backup}）" if res.backup else ""
    return f"Claude Code hook：新增 {len(res.added)} 个，已存在 {len(res.already)} 个{backup}"


def _import_line(conn: sqlite3.Connection, opts: Options) -> str:
    if already_imported(conn):
        return "历史项目：已导入过，跳过"
    rep = importer.run_import(conn, importer.default_sources(opts.home))
    return f"历史项目：导入完成，共 {rep.projects_total} 个项目"


def _autostart_line(opts: Options) -> str:
    try:
        autostart.enable(opts.startup, opts.autostart_runner)
    except autostart.AutostartError as exc:
        return f"开机自启：未开启（{exc}），可以之后运行 attn autostart on"
    return "开机自启：已开启"


def _start_line(opts: Options) -> str:
    running = opts.is_running or attnd_running
    if running():
        return "常驻进程：已经在运行"
    (opts.launch or launch_attnd)()
    if _wait(opts, START_WAIT_S, running):
        return "常驻进程：已在后台启动，任务栏右下角有绿色圆点图标"
    return (f"常驻进程：已发出启动命令，但 {START_WAIT_S:.0f} 秒内没能确认它在运行，"
            f"请看日志 {paths.attn_home() / 'attnd.log'}")


def setup(conn: sqlite3.Connection, opts: Options = Options()) -> list[str]:
    """Raises install.SettingsError (nothing changed) if settings.json cannot be used."""
    lines = [_install_line(install.install(opts.settings))]
    lines.append(_import_line(conn, opts))
    lines.append(_autostart_line(opts))
    lines.append(_start_line(opts))
    lines.append("右键托盘图标 →「实时状态」可以随时看到识别结果")
    return lines


# ---------------------------------------------------------------- teardown

def _stop_line(opts: Options) -> str:
    running = opts.is_running or attnd_running
    if not running():
        return "常驻进程：没有在运行"
    control.request_stop()
    try:
        if _wait(opts, STOP_WAIT_S, lambda: not running()):
            return "常驻进程：已退出"
        pid = _read_pid()
        if pid is not None and (opts.kill or kill_pid)(pid) and _wait(opts, KILL_WAIT_S, lambda: not running()):
            return f"常驻进程：{STOP_WAIT_S:.0f} 秒内没有响应，已强制结束（pid {pid}）"
        return "常驻进程：没能结束，请右键托盘图标点「退出」"
    finally:
        control.clear_stop_request()


def _uninstall_line(opts: Options) -> str:
    try:
        res = install.uninstall(opts.settings)
    except install.SettingsError as exc:
        return f"Claude Code hook：未修改（{exc}）"
    backup = f"（备份：{res.backup}）" if res.backup else ""
    return f"Claude Code hook：移除 {res.removed} 条{backup}"


def teardown(opts: Options = Options()) -> list[str]:
    lines = [_stop_line(opts)]
    lines.append("开机自启：已关闭" if autostart.disable(opts.startup) else "开机自启：本来就没有开启")
    lines.append(_uninstall_line(opts))
    lines.append(f"数据保留在 {paths.attn_home()}，要彻底清除请运行 attn purge --yes")
    return lines
