from __future__ import annotations

import sys

import pytest

from attn import foreground


class TestTitleCleanup:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("✳ Fix login bug", "Fix login bug"),
            ("◐ Fix login bug", "Fix login bug"),
            ("◑  Fix login bug ", "Fix login bug"),
            ("⠋ Refactor", "Refactor"),
            ("Plain title", "Plain title"),
            ("", ""),
        ],
    )
    def test_strip_status(self, raw: str, expected: str):
        assert foreground.strip_status(raw) == expected

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("✳ x", True), ("◐ x", True), ("◒ x", True), ("⠙ x", True), ("x", False), ("C:\\x", False)],
    )
    def test_has_claude_status(self, raw: str, expected: bool):
        assert foreground.has_claude_status(raw) is expected

    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            ("main.py - Attention-agent - Visual Studio Code", "Attention-agent"),
            ("● main.py - Attention-agent - Visual Studio Code", "Attention-agent"),
            ("Attention-agent - Visual Studio Code", "Attention-agent"),
            ("main.py - repo (Workspace) - Visual Studio Code", "repo"),
            ("Welcome - Qoder", None),
            ("x.py - proj - Qoder", "proj"),
            ("Visual Studio Code", None),
            ("Some other window", None),
        ],
    )
    def test_editor_folder(self, title: str, expected: str | None):
        assert foreground.editor_folder(title) == expected


class TestClassify:
    def test_known_apps(self):
        assert foreground.app_kind("WindowsTerminal.exe") == "terminal"
        assert foreground.app_kind("Code.exe") == "editor"
        assert foreground.app_kind("qoder.exe") == "editor"
        assert foreground.app_kind("Codex.exe") == "codex"
        assert foreground.app_kind("chrome.exe") == "other"
        assert foreground.app_kind("") == "other"


class TestSampler:
    def test_fake_sampler(self):
        s = foreground.FakeSampler([foreground.Sample(1000, "a.exe", "t", 0.0)])
        assert s.sample(1000).app == "a.exe"
        assert s.sample(2000) is None

    @pytest.mark.skipif(sys.platform != "win32", reason="Win32 only")
    def test_win32_sampler_returns_sample(self):
        s = foreground.Win32Sampler().sample(123)
        assert s is not None and s.ts == 123
        assert s.idle_s >= 0
        assert isinstance(s.app, str) and isinstance(s.title, str)
