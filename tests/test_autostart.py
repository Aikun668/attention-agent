from __future__ import annotations

import sys
from pathlib import Path

import pytest

from attn import autostart


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def __call__(self, env: dict[str, str]) -> None:
        self.calls.append(env)
        Path(env["ATTN_LNK"]).write_bytes(b"lnk")


def test_enable_creates_shortcut_with_pythonw(tmp_path: Path):
    run = FakeRunner()
    lnk = autostart.enable(startup=tmp_path, runner=run)
    assert lnk == tmp_path / autostart.SHORTCUT_NAME and lnk.exists()
    [env] = run.calls
    assert Path(env["ATTN_TARGET"]).name.lower() == "pythonw.exe"
    assert env["ATTN_ARGS"] == "-m attn.daemon"
    assert autostart.is_enabled(startup=tmp_path)


def test_disable_removes_only_our_shortcut(tmp_path: Path):
    other = tmp_path / "other.lnk"
    other.write_bytes(b"x")
    autostart.enable(startup=tmp_path, runner=FakeRunner())
    assert autostart.disable(startup=tmp_path) is True
    assert not autostart.is_enabled(startup=tmp_path) and other.exists()
    assert autostart.disable(startup=tmp_path) is False


def test_enable_reports_runner_failure(tmp_path: Path):
    def broken(env):
        raise autostart.AutostartError("boom")

    with pytest.raises(autostart.AutostartError):
        autostart.enable(startup=tmp_path, runner=broken)


def test_enable_fails_if_shortcut_not_written(tmp_path: Path):
    with pytest.raises(autostart.AutostartError):
        autostart.enable(startup=tmp_path, runner=lambda env: None)


def test_startup_dir_from_appdata(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert autostart.startup_dir() == tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows Script Host")
def test_real_shortcut_in_temp_dir(tmp_path: Path):
    """真建一个 .lnk，但只建在临时目录，不碰真正的启动文件夹。"""
    lnk = autostart.enable(startup=tmp_path / "启动 dir")
    assert lnk.exists() and lnk.stat().st_size > 0
    assert autostart.disable(startup=tmp_path / "启动 dir")
