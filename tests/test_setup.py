"""attn setup / attn teardown. Nothing real is touched: temp settings.json, a fake
Startup folder, a fake attnd process."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from attn import control, daemon, install, paths, resolver, setup, store


@pytest.fixture(autouse=True)
def no_git(monkeypatch):
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    (h / ".claude").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    (h / ".claude.json").write_text(json.dumps({"projects": {str(work): {}}}), encoding="utf-8")
    return h


def fake_runner(env: dict[str, str]) -> None:
    Path(env["ATTN_LNK"]).write_bytes(b"lnk")


class FakeAttnd:
    """Stands in for the attnd process: launch(), is_running(), kill()."""

    def __init__(self, running: bool = False, starts: bool = True, obeys_stop: bool = True) -> None:
        self.running = running
        self.starts = starts
        self.obeys_stop = obeys_stop
        self.launched = 0
        self.killed: list[int] = []

    def launch(self) -> None:
        self.launched += 1
        if self.starts:
            self.running = True

    def is_running(self) -> bool:
        if self.running and self.obeys_stop and control.take_stop_request():
            self.running = False
        return self.running

    def kill(self, pid: int) -> bool:
        self.killed.append(pid)
        self.running = False
        return True


@pytest.fixture
def proc() -> FakeAttnd:
    return FakeAttnd()


@pytest.fixture
def opts(tmp_path: Path, home: Path, proc: FakeAttnd) -> setup.Options:
    return setup.Options(settings=tmp_path / "claude" / "settings.json", startup=tmp_path / "startup",
                         home=home, autostart_runner=fake_runner, launch=proc.launch,
                         is_running=proc.is_running, kill=proc.kill, sleep=lambda _s: None)


def _hooks(opts: setup.Options) -> dict:
    return json.loads(opts.settings.read_text(encoding="utf-8")).get("hooks", {})


# ---------------------------------------------------------------- setup

def test_setup_does_everything(conn, opts, proc):
    lines = setup.setup(conn, opts)
    assert 3 <= len(lines) <= 5
    text = "\n".join(lines)
    assert set(_hooks(opts)) == set(install.EVENTS)
    assert "新增 5 个" in text
    assert any(p.source == "imported" for p in store.list_projects(conn)) and "导入" in text
    assert (opts.startup / "Attention Agent.lnk").exists() and "开机自启：已开启" in text
    assert proc.launched == 1 and "已在后台启动" in text


def test_setup_twice_changes_nothing(conn, opts, proc):
    setup.setup(conn, opts)
    before = store.list_projects(conn)
    text = "\n".join(setup.setup(conn, opts))
    assert "已存在 5 个" in text and "已导入过，跳过" in text and "已经在运行" in text
    assert proc.launched == 1 and store.list_projects(conn) == before


def test_setup_reports_attnd_that_did_not_start(conn, opts, proc):
    proc.starts = False
    text = "\n".join(setup.setup(conn, opts))
    assert proc.launched == 1 and "没能确认" in text and "attnd.log" in text


def test_setup_stops_on_broken_settings(conn, opts, proc):
    opts.settings.parent.mkdir(parents=True)
    opts.settings.write_text("{ not json", encoding="utf-8")
    with pytest.raises(install.SettingsError):
        setup.setup(conn, opts)
    assert opts.settings.read_text(encoding="utf-8") == "{ not json"
    assert proc.launched == 0 and not (opts.startup / "Attention Agent.lnk").exists()


def test_setup_continues_when_autostart_fails(conn, opts, proc):
    failing = setup.Options(**{**opts.__dict__, "autostart_runner": lambda env: None})
    text = "\n".join(setup.setup(conn, failing))
    assert "开机自启：未开启" in text and proc.launched == 1


def test_already_imported(conn):
    assert not setup.already_imported(conn)
    store.create_project(conn, "x", "discovered", "c:\\x")
    assert not setup.already_imported(conn)
    store.create_project(conn, "y", "imported", "c:\\y")
    assert setup.already_imported(conn)


# ---------------------------------------------------------------- teardown

def test_teardown_undoes_setup_and_keeps_data(conn, opts, proc):
    setup.setup(conn, opts)
    lines = setup.teardown(opts)
    text = "\n".join(lines)
    assert not proc.running and "已退出" in text and proc.killed == []
    assert not (opts.startup / "Attention Agent.lnk").exists() and "开机自启：已关闭" in text
    assert _hooks(opts) == {} and "移除 5 条" in text
    assert str(paths.attn_home()) in text and "attn purge --yes" in text
    assert store.list_projects(conn)  # data kept
    assert not control.stop_requested()


def test_teardown_when_nothing_installed(opts, proc):
    text = "\n".join(setup.teardown(opts))
    assert "没有在运行" in text and "本来就没有开启" in text and "移除 0 条" in text


def test_teardown_kills_attnd_that_ignores_the_request(opts, proc):
    proc.running, proc.obeys_stop = True, False
    daemon.pid_path().parent.mkdir(parents=True, exist_ok=True)
    daemon.pid_path().write_text("4321", encoding="utf-8")
    text = "\n".join(setup.teardown(opts))
    assert proc.killed == [4321] and "强制结束" in text
    assert not control.stop_requested()


@pytest.mark.parametrize("pid_text", [None, "garbage"])
def test_teardown_without_pid_asks_the_user(opts, proc, pid_text):
    proc.running, proc.obeys_stop = True, False
    if pid_text is not None:
        daemon.pid_path().parent.mkdir(parents=True, exist_ok=True)
        daemon.pid_path().write_text(pid_text, encoding="utf-8")
    text = "\n".join(setup.teardown(opts))
    assert proc.killed == [] and "没能结束" in text and "退出" in text


def test_teardown_reports_broken_settings_and_goes_on(opts, proc):
    opts.settings.parent.mkdir(parents=True)
    opts.settings.write_text("{ not json", encoding="utf-8")
    text = "\n".join(setup.teardown(opts))
    assert "Claude Code hook：未修改" in text and "开机自启" in text


# ---------------------------------------------------------------- real lock check

def test_attnd_running_follows_the_instance_lock():
    assert setup.attnd_running() is False
    lock = daemon.InstanceLock(daemon.lock_path())
    assert lock.acquire()
    try:
        assert setup.attnd_running() is True
    finally:
        lock.release()
    assert setup.attnd_running() is False
