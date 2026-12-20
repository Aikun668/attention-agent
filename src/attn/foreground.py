"""Foreground window and keyboard/mouse idle sampling (技术方案 6.1).

Win32 via ctypes: GetForegroundWindow -> process image name + window title,
GetLastInputInfo -> idle seconds. Window titles are kept in memory only for
matching; they are never written to the database (only the matched session /
project id and the process name are).
"""
from __future__ import annotations

import ntpath
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from attn.codex_state import DesktopRoute, desktop_route

# Claude Code sets the terminal tab title to "<status> <session title>":
# ✳ idle, ◐◑◒◓ running (older builds used braille spinner frames).
CLAUDE_STATUS = frozenset("✳◐◑◒◓✻✶✢·") | {chr(c) for c in range(0x2800, 0x2900)}
_STATUS_PREFIX = re.compile("^[" + re.escape("".join(sorted(CLAUDE_STATUS))) + r"\s]+")

TERMINALS = frozenset({"windowsterminal.exe", "openconsole.exe", "conhost.exe"})
EDITORS = {"code.exe": "Visual Studio Code", "code - insiders.exe": "Visual Studio Code - Insiders",
           "qoder.exe": "Qoder", "cursor.exe": "Cursor"}
CODEX_APPS = frozenset({"codex.exe"})
_EDITOR_SUFFIXES = tuple(f" - {name}" for name in sorted(set(EDITORS.values()), key=len, reverse=True))


@dataclass(frozen=True)
class Sample:
    ts: int  # UTC epoch ms
    app: str  # process image name, e.g. WindowsTerminal.exe
    title: str
    idle_s: float
    codex: DesktopRoute | None = None


def is_codex_desktop(path: str) -> bool:
    """The OpenAI.Codex Windows package also ships a binary called ChatGPT.exe."""
    name = ntpath.basename(path).lower()
    return name in CODEX_APPS or (name == "chatgpt.exe" and any(
        part.lower().startswith("openai.codex_") for part in ntpath.normpath(path).split("\\")))


def strip_status(title: str) -> str:
    return _STATUS_PREFIX.sub("", title or "").strip()


def has_claude_status(title: str) -> bool:
    t = (title or "").lstrip()
    return bool(t) and t[0] in CLAUDE_STATUS


def app_kind(app: str) -> str:
    name = (app or "").lower()
    if name in TERMINALS:
        return "terminal"
    if name in EDITORS:
        return "editor"
    if name in CODEX_APPS:
        return "codex"
    return "other"


def editor_folder(title: str) -> str | None:
    """Workspace folder from a VS Code-style title "[● ][file - ]folder[ (Workspace)] - App"."""
    t = (title or "").strip()
    suffix = next((s for s in _EDITOR_SUFFIXES if t.endswith(s)), None)
    if suffix is None:
        return None
    body = t[: -len(suffix)].lstrip("● ").strip()
    if not body:
        return None
    folder = body.rsplit(" - ", 1)[-1].strip()
    folder = re.sub(r"\s*\((Workspace|工作区)\)$", "", folder)
    if folder.lower() in {"welcome", "欢迎", "untitled (workspace)"} or not folder:
        return None
    return folder


class FakeSampler:
    """Deterministic sampler for tests: returns the sample whose ts matches."""

    def __init__(self, samples: Iterable[Sample]) -> None:
        self._by_ts = {s.ts: s for s in samples}

    def sample(self, ts: int) -> Sample | None:
        return self._by_ts.get(ts)


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.GetTickCount64.restype = ctypes.c_ulonglong

    class Win32Sampler:
        def __init__(self, codex_dir: Path | None = None) -> None:
            self._codex_dir = codex_dir or Path.home() / ".codex"

        @staticmethod
        def idle_seconds() -> float:
            info = _LASTINPUTINFO(cbSize=ctypes.sizeof(_LASTINPUTINFO))
            if not _user32.GetLastInputInfo(ctypes.byref(info)):
                return 0.0
            # dwTime is a 32-bit tick count; compare in the same 32-bit space
            now32 = _kernel32.GetTickCount64() & 0xFFFFFFFF
            return ((now32 - info.dwTime) & 0xFFFFFFFF) / 1000.0

        @staticmethod
        def _image(pid: int) -> str:
            # PIDs can be reused while the daemon is running.
            name = ""
            h = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if h:
                try:
                    size = wintypes.DWORD(1024)
                    buf = ctypes.create_unicode_buffer(1024)
                    if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        name = buf.value
                finally:
                    _kernel32.CloseHandle(h)
            return name

        def sample(self, ts: int) -> Sample | None:
            idle = self.idle_seconds()
            hwnd = _user32.GetForegroundWindow()
            if not hwnd:
                return Sample(ts, "", "", idle)
            n = _user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            _user32.GetWindowTextW(hwnd, buf, n + 1)
            pid = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            image = self._image(pid.value)
            route = desktop_route(self._codex_dir) if is_codex_desktop(image) else None
            if hwnd != _user32.GetForegroundWindow():
                return None  # focus changed while looking up this window
            return Sample(ts, ntpath.basename(image), buf.value, idle, route)
