"""Isolated native WebView2 capture; no real attnd, sessions or desktop screenshots.
Build: npm run tauri build -- --debug --no-bundle
Run: python tests/visual_smoke.py --out <empty artifact directory>
Requires Windows, Python playwright, and websockets (sync API).
"""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright, expect
from websockets.sync.server import serve

ROOT = Path(__file__).resolve().parents[1]


def row(i, label, tool, running=True):
    return dict(session_id=f"fixture-{i}", label=label, tool=tool, running=running,
                main=False, unread=False, project=None, project_id=None, last_activity=0)


def frame(lines, pa_alert=None):
    counts = dict(lines=len(lines), projects=0, off_main=0,
                  running=sum(r["running"] for r in lines), unread=0)
    return json.dumps(dict(type="state", data=dict(ready=True, ts=0, counts=counts, lines=lines, pa_alert=pa_alert)))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]



def assert_anchor(pid, margin, ratio):
    """Read *our window's* screen rectangle, not any desktop pixels."""
    ui = ctypes.windll.user32
    ui.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    windows = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        owner = wintypes.DWORD()
        ui.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            r = wintypes.RECT()
            ui.GetWindowRect(hwnd, ctypes.byref(r))
            if r.right-r.left > 180 and r.bottom-r.top > 45:
                windows.append((hwnd, r))
        return True

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    ui.EnumWindows(each, 0)
    for hwnd, r in windows:
        ui.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        ui.MonitorFromWindow.restype = wintypes.HANDLE
        ui.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        if not ui.GetMonitorInfoW(ui.MonitorFromWindow(hwnd, 2), ctypes.byref(info)):
            continue
        m = info.monitor
        if abs((r.left+r.right)-(m.left+m.right)) <= 2 and abs((r.top-m.top)-margin*ratio) <= 1.5:
            return
    raise AssertionError(f"native window is not top-centered at {margin} logical pixels")


def run(out, exe):
    lines = [row(1, "设计需求分析", "claude"), row(2, "生成视频分镜", "codex"),
             row(3, "检查前端布局", "codex"), row(4, "已完成的样例", "codex", False)]
    peers = []

    def connected(ws):
        peers.append(ws)
        ws.send(frame(lines))
        ws.wait_closed()
        peers.remove(ws)

    def update(new, pa_alert=None):
        for ws in list(peers):
            ws.send(frame(new, pa_alert))

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home, serve(connected, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.socket.getsockname()[1]
        Path(home, "api.json").write_text(json.dumps(dict(port=port, pid=os.getpid(), api_version=1,
                                                          url=f"http://127.0.0.1:{port}")))
        debug_port = free_port()
        endpoint = f"http://127.0.0.1:{debug_port}"
        env = dict(os.environ, ATTN_HOME=home, WEBVIEW2_USER_DATA_FOLDER=str(Path(home, "webview")),
                   WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={debug_port} --remote-debugging-address=127.0.0.1")
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, startupinfo=startup,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(150):
                try:
                    with urlopen(endpoint + "/json/list", timeout=.4) as resp:
                        if any(t["type"] == "page" for t in json.load(resp)):
                            break
                except OSError:
                    pass
                if proc.poll() is not None:
                    raise RuntimeError(f"native app exited {proc.returncode}")
                time.sleep(.15)
            else:
                raise RuntimeError("isolated WebView2 debug target did not appear")
            with sync_playwright() as pw:
                browser = pw.chromium.connect_over_cdp(endpoint)
                page = browser.contexts[0].pages[0]
                page.set_default_timeout(6000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                shell = page.locator(".island")

                print("WebView origin:", page.evaluate("location.origin"))

                def capture(name, expected):
                    expect(shell).to_have_attribute("data-state", name)
                    page.wait_for_function("v => Math.abs(innerWidth - v[0]) <= 1 && Math.abs(innerHeight - v[1]) <= 1",
                                           arg=expected)
                    page.evaluate("document.fonts.ready")
                    assert_anchor(proc.pid, 0 if name == "attached" else 6, page.evaluate("devicePixelRatio"))
                    page.screenshot(path=out / f"{name}.png", omit_background=True, scale="css")
                    return shell.bounding_box()

                expect(page.locator(".summary-copy")).to_have_text("3个任务执行中")
                rects = [capture("attached", [312,62])]
                inset = page.locator(".summary .mascot").bounding_box()["x"] - rects[0]["x"]
                assert 48 <= inset <= 55, inset
                mascot = page.locator(".summary .mascot").bounding_box()
                copy = page.locator(".summary-copy").bounding_box()
                arrow = page.locator(".summary .chevron").bounding_box()
                assert copy["x"] - (mascot["x"] + mascot["width"]) >= 24
                assert arrow["x"] - (copy["x"] + copy["width"]) >= 7
                assert rects[0]["x"] + rects[0]["width"] - (arrow["x"] + arrow["width"]) >= 35
                expect(page.locator(".summary-copy")).to_have_css("font-size", "14px")
                expect(page.locator(".summary-copy strong")).to_have_css("font-size", "16px")
                page.get_by_role("button", name="悬浮显示灵动岛").click()
                rects.append(capture("capsule", [226,56]))
                expect(page.locator(".summary-copy")).to_have_css("font-size", "14px")
                expect(page.locator(".summary-copy strong")).to_have_css("font-size", "16px")
                assert page.locator(".summary-copy").bounding_box()["x"] + page.locator(".summary-copy").bounding_box()["width"] <= rects[1]["x"] + rects[1]["width"] - 10
                expect(page.locator(".summary-copy")).to_have_text("3个任务执行中")
                page.get_by_role("button", name="展开执行中的任务").click()
                expect(page.get_by_role("listitem")).to_have_count(3)
                expect(page.locator(".tag")).to_have_text(["执行中"] * 3)
                expect(page.locator(".summary-copy")).to_have_count(0)
                expect(page.get_by_text("已完成的样例")).to_have_count(0)
                rects.append(capture("expanded", [336,196]))
                expect(page.locator(".session-name").first).to_have_css("font-size", "14px")
                expect(page.locator(".tag").first).to_have_css("font-size", "12px")
                expect(page.get_by_role("listitem").first).to_have_css("height", "42px")
                assert [round(r["width"]) for r in rects] == [284,198,308], rects
                assert [round(r["height"]) for r in rects] == [44,34,174], rects
                update([row(i, "较长的对话标题"*8, "unknown") for i in range(8)])
                expect(page.get_by_role("listitem")).to_have_count(8)
                assert page.locator(".card-list").evaluate("e => e.scrollHeight > e.clientHeight")
                assert page.locator(".session-name").first.evaluate("e => e.scrollWidth > e.clientWidth")
                expect(page.locator(".tool-other")).to_have_count(8)
                update([])
                expect(page.get_by_text("暂无执行中的任务")).to_be_visible()
                page.get_by_role("button", name="收起灵动岛").click()
                expect(shell).to_have_attribute("data-state","capsule")
                expect(page.locator(".summary-copy")).to_have_text("0个任务执行中")
                page.keyboard.press("Escape")
                expect(shell).to_have_attribute("data-state","attached")
                def pa_alert(event_id):
                    now = int(time.time() * 1000)
                    return dict(id=event_id, ts=now, expires_at=now+10000,
                                sessions=3, switches=4, window_minutes=5)

                serial = pa_alert(1)
                update(lines, serial)
                notice = page.get_by_role("status").filter(has_text="来回发了 4 次")
                expect(notice).to_be_visible()
                expect(shell).to_have_attribute("data-state", "attached")
                page.wait_for_function("() => innerWidth === 556")
                page.screenshot(path=out / "pa-notice.png", omit_background=True, scale="css")
                expect(notice).to_have_count(0, timeout=6500)
                update(lines, serial)
                page.wait_for_function("() => innerWidth === 312")
                expect(notice).to_have_count(0)
                update(lines, pa_alert(2))
                expect(notice).to_be_visible()
                page.get_by_role("button", name="静音 1 小时").click()
                expect(notice).to_have_count(0)
                update(lines, pa_alert(3))
                page.wait_for_function("() => innerWidth === 312")
                expect(notice).to_have_count(0)
                for ws in list(peers):
                    ws.close()
                expect(page.locator(".summary-copy")).to_have_text("未连接")
                assert not errors, errors
                print("PASS: native attach/capsule/expand; correct sizes; active rows only; overflow, empty, collapse, Escape and disconnect. No WebView runtime errors.")
                print(json.dumps(rects))
        finally:
            proc.terminate()
            proc.wait(timeout=15)
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, default=ROOT / "src-tauri/target/debug/island.exe")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    run(args.out.resolve(), args.exe.resolve())
