"""`attn view`: find the status page, start attnd when needed."""
from __future__ import annotations

import json

from attn import view
from attn.api import server


def write_info(port: int) -> None:
    server.info_path().parent.mkdir(parents=True, exist_ok=True)
    server.info_path().write_text(json.dumps({"port": port}), encoding="utf-8")


def test_opens_running_attnd() -> None:
    write_info(5555)
    opened = []
    ok, msg = view.open_view(is_running=lambda: True, launch=lambda: opened.append("launch"),
                             open_url=opened.append, sleep=lambda s: None)
    assert ok and opened == ["http://127.0.0.1:5555/status"] and "已启动" not in msg


def test_starts_attnd_and_waits_for_api() -> None:
    opened, launched = [], []
    ticks = iter(range(100))

    def sleep(s: float) -> None:
        if next(ticks) == 3:
            write_info(6000)

    ok, msg = view.open_view(is_running=lambda: False, launch=lambda: launched.append(1),
                             open_url=opened.append, sleep=sleep)
    assert ok and launched == [1] and opened == ["http://127.0.0.1:6000/status"] and "已启动" in msg


def test_gives_up_after_timeout() -> None:
    ok, msg = view.open_view(is_running=lambda: True, launch=lambda: None, open_url=lambda u: None,
                             sleep=lambda s: None, wait_s=1.0)
    assert not ok and "attnd.log" in msg


def test_bad_info_file() -> None:
    server.info_path().parent.mkdir(parents=True, exist_ok=True)
    server.info_path().write_text("{oops", encoding="utf-8")
    assert view.status_url() is None
    write_info(0)
    assert view.status_url() is None
