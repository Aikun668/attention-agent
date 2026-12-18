from __future__ import annotations

import json

import pytest

from attn import config, segments
from attn.foreground import Sample


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    monkeypatch.delenv(config.ENV_IDLE, raising=False)


def _write(text: str) -> None:
    p = config.config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_default_threshold():
    assert config.idle_threshold_s() == config.DEFAULT_IDLE_S == 300


def test_set_and_reset():
    config.set_idle_threshold(30)
    assert config.idle_threshold_s() == 30
    assert json.loads(config.config_path().read_text(encoding="utf-8")) == {"idle_threshold_s": 30}
    config.set_idle_threshold(None)
    assert config.idle_threshold_s() == 300
    assert config.load() == {}


@pytest.mark.parametrize("bad", [0, 5, 4000, -1])
def test_out_of_range_rejected(bad):
    with pytest.raises(ValueError):
        config.set_idle_threshold(bad)
    assert not config.config_path().exists()


def test_env_wins_over_file(monkeypatch):
    config.set_idle_threshold(60)
    monkeypatch.setenv(config.ENV_IDLE, "30")
    assert config.idle_threshold_s() == 30
    assert config.idle_source() == "env"


def test_source_labels():
    assert config.idle_source() == "default"
    config.set_idle_threshold(45)
    assert config.idle_source() == "file"


@pytest.mark.parametrize("raw", ["abc", "3", "", "30.5"])
def test_bad_env_falls_back(monkeypatch, raw):
    monkeypatch.setenv(config.ENV_IDLE, raw)
    assert config.idle_threshold_s() == 300


@pytest.mark.parametrize("text", ["not json", "[1]", '{"idle_threshold_s": "x"}',
                                  '{"idle_threshold_s": true}', '{"idle_threshold_s": 2}'])
def test_bad_file_ignored(text):
    _write(text)
    assert config.idle_threshold_s() == 300


def test_other_keys_kept():
    _write('{"other": 1}')
    config.set_idle_threshold(30)
    assert config.load() == {"other": 1, "idle_threshold_s": 30}


def test_matcher_picks_up_change_on_refresh(conn):
    m = segments.Matcher(conn)
    s = Sample(0, "chrome.exe", "x", 40.0)
    assert m.idle_threshold_s == 300 and m.match(s).kind == "outside"
    config.set_idle_threshold(30)
    m.refresh()
    assert m.idle_threshold_s == 30 and m.match(s).kind == "idle"


def test_explicit_threshold_is_fixed(conn):
    m = segments.Matcher(conn, idle_threshold_s=10)
    config.set_idle_threshold(60)
    m.refresh()
    assert m.idle_threshold_s == 10
