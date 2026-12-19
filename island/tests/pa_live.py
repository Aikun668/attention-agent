"""Windows: full PA replay through real SQLite, Engine, loopback API and WebView."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright, expect

from visual_smoke import ROOT, free_port

sys.path.insert(0, str(ROOT.parent / "src"))
from attn import store
from attn.api.hub import StateHub
from attn.api.server import Api, ApiServer
from attn.ingest import Ingest
from attn.rules.engine import Engine


def run(exe: Path, out: Path) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        # Separate source, API descriptor, profile and DB: never touches live user data.
        os.environ["ATTN_HOME"] = home
        db = Path(home) / "replay.db"
        conn = store.connect(db)
        engine, ing, hub = Engine(conn), Ingest(conn), StateHub()
        server = ApiServer(Api(hub, db), port=0)
        publisher = threading.Thread(target=server.serve, daemon=True)
        publisher.start()

        def publish():
            state = engine.tick(store.now_ms())
            hub.publish(state)
            return state

        publish()
        debug = free_port()
        env = dict(os.environ, WEBVIEW2_USER_DATA_FOLDER=str(Path(home, "webview")),
                   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={debug} --remote-debugging-address=127.0.0.1")
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, startupinfo=startup,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            from urllib.request import urlopen
            url = f"http://127.0.0.1:{debug}"
            for _ in range(150):
                try:
                    with urlopen(url+"/json/list", timeout=.4):
                        break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError("PA test app exited early")
                    time.sleep(.15)
            else:
                raise RuntimeError("PA test WebView target unavailable")
            with sync_playwright() as pw:
                page = pw.chromium.connect_over_cdp(url).contexts[0].pages[0]
                page.set_default_timeout(6000)
                expect(page.locator(".summary-copy").locator("strong")).to_be_visible()
                notice = page.locator(".pa-notice")

                def send(sid: str):
                    now = store.now_ms()
                    ing.prompt("codex", sid, now)
                    ing.user_message("codex", sid, now, "replay", 6)

                for s in "abc":
                    send(s)
                assert publish()["pa_alert"] is None
                expect(page.locator(".summary-copy").locator("strong")).to_have_text("3", timeout=5000)
                expect(notice).to_have_count(0)
                for s in "ab":
                    send(s)
                event = publish()["pa_alert"]
                assert event is not None and event["sessions"] == 3 and event["switches"] == 4
                expect(notice).to_be_visible()
                page.wait_for_function("() => innerWidth === 556")
                out.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=out, omit_background=True, scale="css")
                # The server still has the original alert. The client goes quiet anyway.
                expect(notice).to_have_count(0, timeout=6500)
                page.wait_for_function("() => innerWidth === 312")
                assert publish()["pa_alert"] == event
                expect(notice).to_have_count(0)
                print("PASS: A/B/C silent; A/B/C/A/B shows one factual notice; auto-hides and restores original native width.")
        finally:
            proc.terminate()
            proc.wait(timeout=15)
            server.shutdown()
            publisher.join(timeout=4)
            conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--exe", type=Path, default=ROOT / "src-tauri/target/debug/island.exe")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    run(args.exe.resolve(), args.out.resolve())
