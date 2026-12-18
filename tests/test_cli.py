from __future__ import annotations

import json
from pathlib import Path

import pytest

from attn import autostart, cli, config, resolver, store
from attn import setup as setup_mod


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "cli.db"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    (h / ".claude").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    (h / ".claude.json").write_text(
        json.dumps({"projects": {str(work): {}, str(tmp_path / "gone"): {}}}), encoding="utf-8")
    return h


@pytest.fixture(autouse=True)
def no_git(monkeypatch):
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    return tmp_path / "claude" / "settings.json"


def test_install_hooks_needs_yes(settings: Path, capsys):
    assert cli.main(["install-hooks", "--settings", str(settings)]) == 1
    out = capsys.readouterr().out
    assert "--yes" in out and str(settings) in out
    assert not settings.exists()


def test_install_and_uninstall_hooks(settings: Path, capsys):
    assert cli.main(["install-hooks", "--settings", str(settings), "--yes"]) == 0
    assert "已添加 5" in capsys.readouterr().out
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert set(data["hooks"]) == {"SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "Notification"}
    assert cli.main(["install-hooks", "--settings", str(settings), "--yes"]) == 0
    assert "已存在 5" in capsys.readouterr().out
    assert cli.main(["uninstall-hooks", "--settings", str(settings)]) == 0
    assert "移除 5" in capsys.readouterr().out
    assert json.loads(settings.read_text(encoding="utf-8")) == {}


def test_install_hooks_malformed_settings(settings: Path, capsys):
    settings.parent.mkdir(parents=True)
    settings.write_text("{bad", encoding="utf-8")
    assert cli.main(["install-hooks", "--settings", str(settings), "--yes"]) == 1
    assert "不是有效的 JSON" in capsys.readouterr().out
    assert cli.main(["uninstall-hooks", "--settings", str(settings)]) == 1


def test_hook_commands_do_not_create_database(settings: Path, tmp_path: Path):
    cli.main(["--db", str(tmp_path / "no.db"), "uninstall-hooks", "--settings", str(settings)])
    assert not (tmp_path / "no.db").exists()


def test_pause_resume(capsys):
    from attn import paths
    assert cli.main(["pause"]) == 0 and paths.is_paused()
    assert cli.main(["pause"]) == 0
    assert "已经是暂停" in capsys.readouterr().out
    assert cli.main(["resume"]) == 0 and not paths.is_paused()
    assert cli.main(["resume"]) == 0
    assert "没有暂停" in capsys.readouterr().out


def test_purge_needs_yes_then_clears(db: Path, home: Path, capsys):
    cli.main(["--db", str(db), "import", "--home", str(home)])
    capsys.readouterr()
    assert cli.main(["--db", str(db), "purge"]) == 1
    assert "--yes" in capsys.readouterr().out
    conn = store.connect(db)
    assert store.list_projects(conn)
    conn.close()
    assert cli.main(["--db", str(db), "purge", "--yes"]) == 0
    assert "已清除" in capsys.readouterr().out
    conn = store.connect(db)
    assert store.list_projects(conn) == []
    conn.close()


def test_report_for_given_day(db: Path, capsys):
    assert cli.main(["--db", str(db), "report", "--day", "2026-12-14"]) == 0
    out = capsys.readouterr().out
    assert "12月14日复盘" in out and "未声明主线" in out and "没有记录到投入时间" in out


def test_report_defaults_to_today(db: Path, capsys):
    assert cli.main(["--db", str(db), "report"]) == 0
    today = store.day_of(store.now_ms())
    assert f"{today.month}月{today.day}日复盘" in capsys.readouterr().out


def test_report_bad_day_rejected(db: Path, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--db", str(db), "report", "--day", "12/14"])
    assert exc.value.code == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 2
    assert "usage" in capsys.readouterr().out.lower()


def test_import_prints_counts(db: Path, home: Path, capsys):
    assert cli.main(["--db", str(db), "import", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert "项目总数 1" in out
    assert "未归类 1" in out
    c = store.connect(db)
    assert [p.source for p in store.list_projects(c)] == ["imported"]
    c.close()


def test_projects_lists_names_and_methods(db: Path, home: Path, capsys):
    cli.main(["--db", str(db), "import", "--home", str(home)])
    capsys.readouterr()
    assert cli.main(["--db", str(db), "projects"]) == 0
    out = capsys.readouterr().out
    assert "work" in out and "dir" in out and "imported" in out


def test_projects_summary_has_no_paths(db: Path, home: Path, tmp_path: Path, capsys):
    cli.main(["--db", str(db), "import", "--home", str(home)])
    capsys.readouterr()
    assert cli.main(["--db", str(db), "projects", "--summary"]) == 0
    out = capsys.readouterr().out
    assert "项目总数 1" in out
    assert str(tmp_path) not in out and "work" not in out


def test_projects_on_empty_db(db: Path, capsys):
    assert cli.main(["--db", str(db), "projects"]) == 0
    assert "项目总数 0" in capsys.readouterr().out


def test_run_starts_daemon(monkeypatch):
    from attn import daemon
    monkeypatch.setattr(daemon, "main", lambda: 7)
    assert cli.main(["run"]) == 7


# ---------------------------------------------------------------- autostart

@pytest.fixture
def startup(tmp_path: Path, monkeypatch) -> Path:
    """Never the real Startup folder, never real PowerShell."""
    from attn import autostart
    folder = tmp_path / "Startup"
    monkeypatch.setattr(autostart, "startup_dir", lambda: folder)
    monkeypatch.setattr(autostart, "_powershell",
                        lambda env: Path(env["ATTN_LNK"]).write_bytes(b"lnk"))
    return folder


def test_autostart_on_status_off(startup: Path, capsys):
    from attn import autostart
    assert cli.main(["autostart", "status"]) == 0
    assert "未开启" in capsys.readouterr().out
    assert cli.main(["autostart", "on"]) == 0
    lnk = startup / autostart.SHORTCUT_NAME
    assert lnk.exists() and str(lnk) in capsys.readouterr().out
    assert cli.main(["autostart", "status"]) == 0
    assert "已开启" in capsys.readouterr().out
    assert cli.main(["autostart", "off"]) == 0
    assert "已关闭" in capsys.readouterr().out and not lnk.exists()
    assert cli.main(["autostart", "off"]) == 0
    assert "本来就没有开启" in capsys.readouterr().out


def test_autostart_explicit_startup_folder(startup: Path, tmp_path: Path):
    from attn import autostart
    other = tmp_path / "elsewhere"
    assert cli.main(["autostart", "on", "--startup", str(other)]) == 0
    assert (other / autostart.SHORTCUT_NAME).exists() and not startup.exists()


def test_autostart_on_failure_reported(startup: Path, monkeypatch, capsys):
    from attn import autostart

    def broken(env):
        raise autostart.AutostartError("创建快捷方式失败（退出码 1）")

    monkeypatch.setattr(autostart, "_powershell", broken)
    assert cli.main(["autostart", "on"]) == 1
    assert "未开启" in capsys.readouterr().out
    assert not autostart.is_enabled()


def test_autostart_needs_action():
    with pytest.raises(SystemExit):
        cli.main(["autostart"])


# ---------------------------------------------------------------- status / report --since / idle

def test_status_without_attnd(db: Path, capsys):
    assert cli.main(["--db", str(db), "status"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("实时状态 · ") and "attnd 没有在运行" in out and "【采集器】" in out


def test_report_since(db: Path, capsys):
    assert cli.main(["--db", str(db), "report", "--since", "30m"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("最近 30 分钟复盘（") and "这段时间没有记录到投入时间" in out


@pytest.mark.parametrize("argv", [["report", "--since", "30"], ["report", "--since", "2h", "--day", "2026-12-14"]])
def test_report_since_rejects_bad_input(db: Path, argv):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--db", str(db), *argv])
    assert exc.value.code == 2


def test_idle_show_set_reset(monkeypatch, capsys):
    monkeypatch.delenv(config.ENV_IDLE, raising=False)
    assert cli.main(["idle"]) == 0
    assert "300 秒（来自默认值）" in capsys.readouterr().out
    assert cli.main(["idle", "30"]) == 0
    out = capsys.readouterr().out
    assert config.idle_threshold_s() == 30 and "30 秒" in out and "几秒内生效" in out
    assert cli.main(["idle", "abc"]) == 1
    assert cli.main(["idle", "5"]) == 1
    assert config.idle_threshold_s() == 30
    assert cli.main(["idle", "reset"]) == 0
    assert config.idle_threshold_s() == 300
    monkeypatch.setenv(config.ENV_IDLE, "45")
    assert cli.main(["idle"]) == 0
    assert "环境变量" in capsys.readouterr().out


# ---------------------------------------------------------------- setup / teardown

@pytest.fixture
def fake_attnd(monkeypatch):
    state = {"running": False, "launched": 0}

    def launch():
        state["launched"] += 1
        state["running"] = True

    monkeypatch.setattr(setup_mod, "launch_attnd", launch)
    monkeypatch.setattr(setup_mod, "attnd_running", lambda: state["running"])
    monkeypatch.setattr(autostart, "_powershell", lambda env: Path(env["ATTN_LNK"]).write_bytes(b"x"))
    return state


def _setup_args(settings: Path, tmp_path: Path, home: Path) -> list[str]:
    return ["--settings", str(settings), "--startup", str(tmp_path / "startup"), "--home", str(home)]


def test_setup_needs_yes(db, settings, tmp_path, home, fake_attnd, capsys):
    assert cli.main(["--db", str(db), "setup", *_setup_args(settings, tmp_path, home)]) == 1
    assert "--yes" in capsys.readouterr().out
    assert not settings.exists() and fake_attnd["launched"] == 0


def test_setup_and_teardown(db, settings, tmp_path, home, fake_attnd, capsys):
    assert cli.main(["--db", str(db), "setup", "--yes", *_setup_args(settings, tmp_path, home)]) == 0
    out = capsys.readouterr().out
    assert "新增 5 个" in out and "已开启" in out and "已在后台启动" in out
    assert fake_attnd["launched"] == 1 and (tmp_path / "startup" / autostart.SHORTCUT_NAME).exists()
    fake_attnd["running"] = False  # pretend it already exited
    assert cli.main(["teardown", "--settings", str(settings), "--startup", str(tmp_path / "startup")]) == 0
    out = capsys.readouterr().out
    assert "没有在运行" in out and "开机自启：已关闭" in out and "移除 5 条" in out and "purge" in out


def test_setup_with_broken_settings(db, settings, tmp_path, home, fake_attnd, capsys):
    settings.parent.mkdir(parents=True)
    settings.write_text("{ nope", encoding="utf-8")
    assert cli.main(["--db", str(db), "setup", "--yes", *_setup_args(settings, tmp_path, home)]) == 1
    assert "什么都没改" in capsys.readouterr().out and fake_attnd["launched"] == 0
