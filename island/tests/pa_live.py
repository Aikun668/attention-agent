"""Replay only foreground inputs. The daemon, clocks, API and WebView2 are real."""
from __future__ import annotations

import argparse
import base64
from contextlib import closing
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright, expect

from visual_smoke import ROOT, assert_anchor, free_port

# The PA backend can live in a separate worktree from the Island UI.
sys.path.insert(0, str(Path(os.environ.get("ATTN_TEST_BACKEND", ROOT.parent)) / "src"))
from attn import collect, daemon, store
from attn.codex_state import DesktopRoute
from attn.foreground import Sample
from attn.ingest import Ingest


class Selection:
    sid = "a"

    def sample(self, ts):
        if self.sid == "b":
            return Sample(ts, "WindowsTerminal.exe", "◐ Sample B", 0)
        return Sample(ts, "Codex.exe", "", 0, DesktopRoute("codex_route", self.sid))


def check_region(hwnd, ratio, bubble, view="attached"):
    """Read the actual Windows clip region, including where the bubble used to be."""
    gdi = ctypes.windll.gdi32
    gdi.CreateRectRgn.restype = wintypes.HANDLE
    gdi.PtInRegion.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int]
    gdi.DeleteObject.argtypes = [wintypes.HANDLE]
    ui = ctypes.windll.user32
    ui.GetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE]
    rgn = gdi.CreateRectRgn(0, 0, 0, 0)
    try:
        assert ui.GetWindowRgn(hwnd, rgn) > 0

        def inside(x, y):
            return bool(gdi.PtInRegion(rgn, round(x * ratio), round(y * ratio)))

        center = 202
        assert inside(center, 22)
        if view == "attached":
            assert inside(center, 73) == bubble
            assert not inside(center, 117) and not inside(15, 73)
        else:
            assert inside(center, 143)
            assert inside(center, 360) == (view == "today")
            assert inside(center + 177, 100) == (view == "today")
            assert not inside(center, 490)
    finally:
        gdi.DeleteObject(rgn)


def run(exe: Path, out: Path, record: bool) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        db = Path(home) / "replay.db"
        os.environ.update(ATTN_HOME=home, ATTN_DB=str(db), ATTN_PORT="0")
        with closing(store.connect(db)) as conn:
            ing = Ingest(conn)
            for sid, tool in [("a", "codex"), ("b", "claude"), ("c", "codex")]:
                ing.touch(tool, sid, store.now_ms(), title="Sample " + sid.upper())
                if sid != "c":
                    ing.prompt(tool, sid, store.now_ms())
        selection = Selection()
        stop = threading.Event()
        backend = threading.Thread(target=daemon.main, daemon=True, kwargs=dict(
            sampler_factory=lambda: selection, wait=lambda *_: stop.wait(),
            collectors_factory=lambda c: collect.CollectorSet(
                c, codex_dir=Path(home) / "codex", claude_projects_dir=Path(home) / "claude")))
        backend.start()
        descriptor = Path(home, "api.json")
        for _ in range(100):
            if descriptor.exists():
                break
            time.sleep(.05)
        api = json.loads(descriptor.read_text())["url"]

        def selected(sid):
            selection.sid = sid
            observed_at = None
            for _ in range(80):
                with urlopen(api + "api/state", timeout=2) as resp:
                    state = json.load(resp)
                fg = state.get("foreground") or {}
                if fg.get("session_id") == sid:
                    # The API enriches the last rules snapshot with a newer
                    # sampler reading. Wait for rules to start after publication.
                    if observed_at is None:
                        observed_at = store.now_ms()
                    if state["ts"] > observed_at:
                        assert state["counts"]["running"] == 2
                        return state
                time.sleep(.1)
            raise AssertionError(f"Missing foreground selection {sid}")

        debug = free_port()
        env = dict(os.environ, WEBVIEW2_USER_DATA_FOLDER=str(Path(home, "webview")),
                   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={debug} --remote-debugging-address=127.0.0.1")
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, startupinfo=startup,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            url = f"http://127.0.0.1:{debug}"
            for _ in range(150):
                try:
                    with urlopen(url+"/json/list", timeout=.4) as response:
                        if any(p["type"] == "page" for p in json.load(response)):
                            break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError("PA test app exited early")
                    time.sleep(.15)
            else:
                raise RuntimeError("PA test WebView target unavailable")
            with sync_playwright() as pw:
                page = pw.chromium.connect_over_cdp(url).contexts[0].pages[0]
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.set_default_timeout(6000)
                expect(page.locator(".summary-copy strong")).to_have_text("2")
                ratio = page.evaluate("devicePixelRatio")
                hwnd = assert_anchor(proc.pid, 0, ratio)
                notice = page.locator(".pa-notice")
                island = page.locator(".island")
                out.parent.mkdir(parents=True, exist_ok=True)

                def capture(path):
                    page.screenshot(path=path, omit_background=True,
                                    clip=dict(x=34, y=0, width=336, height=111))

                focus = []
                ctypes.windll.user32.GetForegroundWindow.restype = wintypes.HWND

                def observe_focus():
                    while not stop.wait(.025):
                        focus.append(ctypes.windll.user32.GetForegroundWindow())

                threading.Thread(target=observe_focus, daemon=True).start()
                for s in "abc":
                    state = selected(s)
                    assert not state["pa_warm"] and state["pa_alert"] is None
                expect(island).to_have_attribute("data-warning", "false")
                expect(notice).to_have_count(0)
                check_region(hwnd, ratio, False)
                capture(out.with_name("normal.png"))
                if record:
                    cdp = page.context.new_cdp_session(page)
                    frames = []

                    def receive(frame):
                        cdp.send("Page.screencastFrameAck", {"sessionId": frame["sessionId"]})
                        frames.append((frame["metadata"]["timestamp"], frame["data"]))

                    cdp.on("Page.screencastFrame", receive)
                    cdp.send("Page.startScreencast", {"format": "png", "everyNthFrame": 1})
                    page.wait_for_timeout(600)
                state = selected("a")
                assert state["pa_warm"] and state["pa_alert"] is None
                expect(island).to_have_attribute("data-warning", "true")
                expect(notice).to_have_count(0)
                page.wait_for_timeout(550)
                capture(out.with_name("warm.png"))
                page.evaluate("""() => {
                    window.edges = [];
                    let visible = false;
                    new MutationObserver(() => {
                        const next = !!document.querySelector('.pa-notice');
                        if (next !== visible) window.edges.push([performance.now(), Date.now()]);
                        visible = next;
                    }).observe(document.querySelector('#root'), {childList:true,subtree:true});
                }""")
                event = selected("c")["pa_alert"]
                assert event and (event["sessions"], event["switches"]) == (3, 4)
                expect(notice).to_have_text("最近 5 分钟，切换有点频繁")
                expect(island).to_have_attribute("data-state", "attached")
                page.wait_for_timeout(400)
                check_region(hwnd, ratio, True)
                capture(out)
                assert selected("b")["pa_alert"] == event
                expect(notice).to_have_count(0, timeout=6500)
                # Compare the DOM removal with the actual native clip. Keep
                # the original 650ms assertion even if it has already passed.
                removed = page.evaluate("window.edges.at(-1)?.[1]")
                limit = time.monotonic() + .65
                while time.monotonic() < limit:
                    try:
                        check_region(hwnd, ratio, False)
                        print("Click area retracted within", int(time.time()*1000) - removed, "ms of hiding")
                        break
                    except AssertionError:
                        page.wait_for_timeout(20)
                page.wait_for_timeout(max(0, (limit - time.monotonic()) * 1000))
                try:
                    check_region(hwnd, ratio, False)
                except AssertionError:
                    print("Native region still covers the bubble. State:", island.get_attribute("data-state"),
                          "edges:", page.evaluate("window.edges"), "errors:", errors)
                    capture(out.with_name("failed-retraction.png"))
                    raise
                capture(out.with_name("retracted.png"))
                if record:
                    cdp.send("Page.stopScreencast")
                    folder = out.parent / "record"
                    folder.mkdir(exist_ok=True)
                    for i, (_, data) in enumerate(frames):
                        (folder / f"{i:04d}.png").write_bytes(base64.b64decode(data))
                    (folder / "time.json").write_text(json.dumps([t for t, _ in frames]))
                # The server may already have expired the original envelope.
                assert selected("a")["pa_alert"] in (event, None)
                page.wait_for_timeout(1100)
                expect(notice).to_have_count(0)
                expect(page.locator(".summary-copy strong")).to_have_text("2")
                (show, at), (hide, end) = page.evaluate("window.edges")
                print(f"Published -> shown: {at-event['ts']}ms; timer: {hide-show:.1f}ms, wall: {end-at}ms")
                assert 4800 <= hide - show <= 5300, hide - show
                assert focus and hwnd not in focus, "notice activated the island"
                with closing(store.connect(db, read_only=True)) as conn:
                    assert conn.execute("SELECT count(*) FROM user_messages").fetchone()[0] == 0
                print(f"PASS: A/B/C silent, A warm, C one bubble, further B/A no repeat. "
                      f"{hide-show:.0f}ms visible; focus samples={len(focus)}, island active=0; "
                      f"native area restored; running=2, sent=0; scale={ratio}.")
                page.get_by_role("button", name="展开执行中的任务").click()
                expect(island).to_have_attribute("data-settled", "true")
                expect(page.locator(".mini rect")).to_have_count(7)
                check_region(hwnd, ratio, False, "expanded")
                page.get_by_role("button", name="展开今日注意力").click()
                expect(island).to_have_attribute("data-settled", "true")
                expect(page.locator(".plot")).to_be_visible()
                expect(page.locator(".chats bdi")).to_have_count(3)
                expect(page.locator(".longest")).to_be_enabled()
                expect(page.locator(".view-tabs [aria-pressed=true]")).to_have_text("全天")
                expect(page.locator(".reading")).to_contain_text("切换")
                expect(page.locator(".plot .running").first).to_be_attached()
                expect(page.locator(".plot .other").first).to_be_attached()
                check_region(hwnd, ratio, False, "today")
                page.screenshot(path=out.with_name("today.png"), omit_background=True)
                page.keyboard.press("Escape")
                expect(island).to_have_attribute("data-state", "expanded")
                expect(island).to_have_attribute("data-settled", "true")
                check_region(hwnd, ratio, False, "expanded")
                assert not errors, errors
                print("PASS: daemon -> WebSocket -> two charts; Windows click region grew and retracted.")
        finally:
            stop.set()
            proc.terminate()
            proc.wait(timeout=15)
            backend.join(timeout=12)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--exe", type=Path, default=ROOT / "src-tauri/target/debug/island.exe")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--record", action="store_true")
    args = p.parse_args()
    run(args.exe.resolve(), args.out.resolve(), args.record)
