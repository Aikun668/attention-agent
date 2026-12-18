from __future__ import annotations

import json
from pathlib import Path

import pytest

from attn import install

EXE = Path("C:/Users/某人/proj/.venv/Scripts/attn-hook.exe")
FOREIGN = {"type": "command", "command": "echo other-tool"}


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    return tmp_path / ".claude" / "settings.json"


def write(p: Path, data: object) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def read(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def ours(data: dict, event: str) -> list[dict]:
    return [h for g in data.get("hooks", {}).get(event, []) for h in g.get("hooks", [])
            if install.is_ours(h)]


def test_install_adds_all_five_events(settings: Path):
    write(settings, {"model": "x"})
    res = install.install(settings, EXE)
    data = read(settings)
    assert data["model"] == "x"
    assert res.added == list(install.EVENTS)
    for ev in install.EVENTS:
        [h] = ours(data, ev)
        assert h["type"] == "command" and install.MARKER in h["command"]
        assert EXE.as_posix() in h["command"]


def test_install_keeps_existing_hooks(settings: Path):
    write(settings, {"hooks": {"Stop": [{"matcher": "", "hooks": [FOREIGN]}]}})
    install.install(settings, EXE)
    data = read(settings)
    assert data["hooks"]["Stop"][0] == {"matcher": "", "hooks": [FOREIGN]}
    assert len(ours(data, "Stop")) == 1


def test_install_is_idempotent(settings: Path):
    write(settings, {})
    install.install(settings, EXE)
    res = install.install(settings, EXE)
    assert res.added == [] and res.already == list(install.EVENTS)
    assert all(len(ours(read(settings), ev)) == 1 for ev in install.EVENTS)


def test_install_backs_up_first(settings: Path):
    original = {"hooks": {"Stop": [{"hooks": [FOREIGN]}]}, "env": {"A": "1"}}
    write(settings, original)
    res = install.install(settings, EXE)
    assert res.backup is not None and res.backup.exists()
    assert read(res.backup) == original
    assert res.backup.parent == settings.parent


def test_install_creates_missing_file_without_backup(settings: Path):
    res = install.install(settings, EXE)
    assert res.backup is None
    assert len(ours(read(settings), "SessionStart")) == 1


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", '{"hooks": []}', '{"hooks": {"Stop": {}}}'])
def test_install_refuses_malformed_settings(settings: Path, content: str):
    settings.parent.mkdir(parents=True)
    settings.write_text(content, encoding="utf-8")
    with pytest.raises(install.SettingsError):
        install.install(settings, EXE)
    assert settings.read_text(encoding="utf-8") == content
    assert list(settings.parent.iterdir()) == [settings]  # no backup, no temp file left


def test_uninstall_removes_only_marked(settings: Path):
    write(settings, {"hooks": {"Stop": [{"matcher": "", "hooks": [FOREIGN]}]}})
    install.install(settings, EXE)
    res = install.uninstall(settings)
    assert res.removed == len(install.EVENTS)
    assert read(settings) == {"hooks": {"Stop": [{"matcher": "", "hooks": [FOREIGN]}]}}


def test_uninstall_restores_shape_when_only_ours(settings: Path):
    write(settings, {"model": "x"})
    install.install(settings, EXE)
    install.uninstall(settings)
    assert read(settings) == {"model": "x"}


def test_uninstall_keeps_foreign_handler_in_shared_group(settings: Path):
    mine = {"type": "command", "command": install.hook_command(EXE)}
    write(settings, {"hooks": {"Stop": [{"hooks": [FOREIGN, mine]}]}})
    install.uninstall(settings)
    assert read(settings) == {"hooks": {"Stop": [{"hooks": [FOREIGN]}]}}


def test_uninstall_without_ours_does_not_write(settings: Path):
    write(settings, {"hooks": {"Stop": [{"hooks": [FOREIGN]}]}})
    before = settings.read_bytes()
    res = install.uninstall(settings)
    assert res.removed == 0 and res.backup is None
    assert settings.read_bytes() == before


def test_uninstall_missing_file(settings: Path):
    res = install.uninstall(settings)
    assert res.removed == 0 and not settings.exists()


def test_hook_command_quotes_path_with_spaces():
    cmd = install.hook_command(Path("C:/Program Files/x/attn-hook.exe"))
    assert cmd.startswith('"C:/Program Files/x/attn-hook.exe"') and cmd.endswith(install.MARKER)


def test_is_ours_rejects_non_dict_and_other_commands():
    assert not install.is_ours("x")
    assert not install.is_ours(FOREIGN)
    assert not install.is_ours({"type": "command", "command": 5})


def test_preserves_non_ascii_and_key_order(settings: Path):
    write(settings, {"z": "杨", "a": 1})
    install.install(settings, EXE)
    text = settings.read_text(encoding="utf-8")
    assert "杨" in text
    assert list(read(settings))[:2] == ["z", "a"]
