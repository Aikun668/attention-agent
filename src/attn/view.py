"""`attn view`: open the live status page in the browser, starting attnd if needed.

dev/状态视图.cmd runs this, so the user can double-click it for the manual check.
The page is served by attnd itself (/status); its address comes from api.json.
"""
from __future__ import annotations

import json
import time
import webbrowser
from collections.abc import Callable

from attn import setup
from attn.api import server

WAIT_S = 15.0
POLL_S = 0.25


def status_url() -> str | None:
    try:
        info = json.loads(server.info_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    port = info.get("port") if isinstance(info, dict) else None
    return f"http://127.0.0.1:{port}/status" if isinstance(port, int) and port > 0 else None


def open_view(*, is_running: Callable[[], bool] = setup.attnd_running,
              launch: Callable[[], None] = setup.launch_attnd,
              open_url: Callable[[str], object] = webbrowser.open,
              sleep: Callable[[float], None] = time.sleep, wait_s: float = WAIT_S) -> tuple[bool, str]:
    """(ok, message for the console)."""
    started = False
    if not is_running():
        launch()
        started = True
    waited = 0.0
    url = status_url()
    while url is None and waited < wait_s:
        sleep(POLL_S)
        waited += POLL_S
        url = status_url()
    if url is None:
        return False, ("attnd 没有在 {:.0f} 秒内提供状态页。看一下 %LOCALAPPDATA%\\AttentionAgent\\attnd.log"
                       .format(wait_s))
    open_url(url)
    return True, ("已启动 attnd，" if started else "") + f"状态页：{url}"
