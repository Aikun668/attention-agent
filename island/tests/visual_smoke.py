"""Isolated native WebView2 capture; no real attnd, sessions or desktop screenshots.
Build: npm run tauri build -- --debug --no-bundle
Run: python tests/visual_smoke.py --out <empty artifact directory>
Requires Windows, Python playwright, and websockets (sync API).
"""
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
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


def frame(lines, **flags):
    counts = dict(lines=len(lines), projects=0, off_main=0,
                  running=sum(r["running"] for r in lines), unread=0)
    return json.dumps(dict(type="state", data=dict(ready=True, ts=0, counts=counts, lines=lines, **flags)))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def chart_sample():
    """Repeatable illustrative day for comparing the two states to B3."""
    start = int(datetime(2026, 12, 19, 9, tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)
    step = 900_000
    peaks = [1,1,2,2,3,3,4,3,2,2,1,2,0,0,0,0,1,1,2,2,3,4,3,2,1,1,1,2,2,2,1,1]
    counts = [0,0,0,1,1,5,7,5,1,1,0,1,0,0,0,0,0,0,1,1,2,7,3,1,0,1,0,1,1,1,0,1]
    bins = []
    for i, (peak, count) in enumerate(zip(peaks, counts)):
        running = {5: 4, 6: 6, 7: 3, 21: 1}.get(i, 0)
        bins.append(dict(peak=peak, running=running, complete=count-running, other=0))
    spans = [(0,52,0), (52,58,1), (58,72,0), (72,76,3)]
    spans += [(m,m+2,i%4) for i,m in enumerate(range(76,120,2))]
    spans += [(120,145,0), (145,163,3), (163,176,0), (176,180,1), (240,276,3), (276,296,2)]
    spans += [(m,m+3,i%4) for i,m in enumerate(range(296,359,3))]
    spans += [(370,418,2), (418,423,1), (423,444,2), (444,476,0), (476,480,1)]
    visits = [[start+a*60000, start+b*60000, i] for a,b,i in spans]
    noon, end = start + 12*step, start + 32*step
    periods = dict(all=dict(start=start, end=end, order=[0, 2, 3, 1], longest=visits[0]),
                   am=dict(start=start, end=noon, order=[0, 1, 2, 3], longest=visits[0]),
                   pm=dict(start=noon, end=end, order=[2, 3, 0, 1], longest=visits[-5]))
    return dict(day=start-36*step, start=start, end=end, step=step, bins=bins,
                labels=["需求分析", "视频分镜", "前端布局", "测试用例"],
                visits=visits, slots=[0, 1, 2, 3], periods=periods)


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
            return hwnd
    raise AssertionError(f"native window is not top-centered at {margin} logical pixels")


def run(out, exe):
    lines = [row(1, "设计需求分析", "claude"), row(2, "生成视频分镜", "codex"),
             row(3, "检查前端布局", "codex"), row(4, "已完成的样例", "codex", False)]
    peers = []
    initial = {}
    chart = chart_sample()
    requests = []

    def connected(ws):
        peers.append(ws)
        ws.send(frame(lines, **initial))
        try:
            for command in ws:
                assert command == "today"
                requests.append(command)
                ws.send(json.dumps(dict(type="today", data=chart)))
        finally:
            peers.remove(ws)

    def update(new, **flags):
        for ws in list(peers):
            ws.send(frame(new, **flags))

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
                page.set_default_timeout(12000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                shell = page.locator(".island")

                print("WebView origin:", page.evaluate("location.origin"))
                def capture(name, expected):
                    expect(shell).to_have_attribute("data-state", name)
                    expect(shell).to_have_attribute("data-settled", "true")
                    page.evaluate("document.fonts.ready")
                    assert_anchor(proc.pid, 0, page.evaluate("devicePixelRatio"))
                    rect = shell.bounding_box()
                    page.screenshot(path=out / f"{name}.png", omit_background=True,
                                    clip=dict(x=rect["x"] - 12, y=0, width=rect["width"] + 24,
                                              height=rect["y"] + rect["height"] + 14))
                    assert [round(rect["width"]), round(rect["height"])] == expected, rect
                    assert abs(rect["x"] + rect["width"] / 2 - page.evaluate("innerWidth") / 2) < 0.1, rect
                    assert abs(rect["y"] - (0 if name == "attached" else 10)) < 0.1, rect
                    pet = page.locator(".mascot").bounding_box()
                    assert pet["width"] == 28 and abs(pet["height"] - 28 * 35 / 60) < 0.1, pet
                    header = 36 if name in ("expanded", "today") else rect["height"]
                    assert abs(pet["y"] + pet["height"] / 2 - rect["y"] - header / 2) < 0.1, pet
                    return rect

                def check_capsule_spacing():
                    pet = page.locator(".mascot").bounding_box()
                    rule = page.locator(".summary .rule").bounding_box()
                    text = page.locator(".summary-copy").bounding_box()
                    box = shell.bounding_box()
                    outer = (pet["x"] - box["x"], box["x"] + box["width"] - text["x"] - text["width"])
                    inner = (rule["x"] - pet["x"] - pet["width"], text["x"] - rule["x"] - rule["width"])
                    assert all(abs(gap - 22) <= 2 for gap in outer), outer
                    assert min(inner) >= 7 and abs(inner[0] - inner[1]) < 1, inner

                expect(page.locator(".summary-copy")).to_have_text("3个任务执行中")
                rects = [capture("attached", [284,44])]
                inset = page.locator(".summary .mascot").bounding_box()["x"] - rects[0]["x"]
                assert 48 <= inset <= 55, inset
                mascot = page.locator(".summary .mascot").bounding_box()
                copy = page.locator(".summary-copy").bounding_box()
                arrow = page.locator(".summary .chevron").bounding_box()
                icon_gap = copy["x"] - (mascot["x"] + mascot["width"])
                arrow_gap = arrow["x"] - (copy["x"] + copy["width"])
                assert abs(icon_gap - 27) < 0.5, icon_gap
                assert abs(icon_gap - arrow_gap) <= 4, (icon_gap, arrow_gap)
                assert rects[0]["x"] + rects[0]["width"] - (arrow["x"] + arrow["width"]) >= 35
                expect(page.locator(".summary-copy")).to_have_css("font-size", "14px")
                expect(page.locator(".summary-copy strong")).to_have_css("font-size", "16px")
                assert not requests
                page.get_by_role("button", name="展开执行中的任务").click()
                expect(page.get_by_role("listitem")).to_have_count(3)
                expect(page.locator(".tag")).to_have_text(["执行中"] * 3)
                expect(page.get_by_text("已完成的样例")).to_have_count(0)
                rects.append(capture("expanded", [308,189]))
                pet = page.locator(".mascot").bounding_box()
                tool = page.locator(".tool-icon").first.bounding_box()
                assert pet["x"] == tool["x"] and pet["width"] == tool["width"], (pet, tool)
                expect(page.locator(".summary-copy")).to_have_count(0)
                expect(page.locator(".session-name").first).to_have_css("font-size", "14px")
                expect(page.locator(".tag").first).to_have_css("font-size", "12px")
                expect(page.get_by_role("listitem").first).to_have_css("height", "42px")
                entry = page.get_by_role("button", name="展开今日注意力")
                expect(entry).to_be_visible()
                expect(page.locator(".mini rect").first).to_be_attached()
                strip = page.locator(".mini").bounding_box()
                assert strip["height"] == 4 and strip["x"] == tool["x"]
                assert page.locator(".today-arrow").bounding_box()["height"] <= 10
                assert entry.bounding_box()["height"] >= 24
                assert page.locator(".today-title").evaluate("e => getComputedStyle(e).opacity") == "0"
                # Click the padding to the left of the chevron, outside the 4px ribbon.
                request_count = len(requests)
                entry.click(position={"x": 180, "y": 4})
                rects.append(capture("today", [368,459]))
                assert len(requests) == request_count
                expect(page.locator(".card-row")).to_have_count(3)
                expect(page.locator(".today-title")).to_have_text("今日注意力")
                for heading in ["对话时间轴", "并行任务与切换", "今日数据"]:
                    expect(page.get_by_text(heading, exact=True)).to_have_count(0)
                plot = page.locator(".plot").bounding_box()
                timeline = page.locator(".time-track .ribbon").bounding_box()
                assert plot["x"] == timeline["x"] and plot["width"] == timeline["width"] == 320
                last = page.locator(".time-axis span").last.bounding_box()
                assert rects[-1]["y"] + rects[-1]["height"] - last["y"] - last["height"] >= 12
                assert page.locator(".chart-body").evaluate(
                    "el => el.getBoundingClientRect().bottom < document.querySelector('.island').getBoundingClientRect().bottom")
                page.locator(".switch-chart").hover(position={"x": 63, "y": 45})
                expect(page.locator(".reading")).to_contain_text("10:30")
                expect(page.locator(".reading")).to_contain_text("执行中 6")
                page.get_by_role("button", name="收起今日注意力").click()
                expect(shell).to_have_attribute("data-state", "expanded")
                expect(shell).to_have_attribute("data-settled", "true")
                entry.click()
                expect(shell).to_have_attribute("data-state", "today")
                page.keyboard.press("Escape")
                expect(shell).to_have_attribute("data-state", "expanded")
                expect(shell).to_have_attribute("data-settled", "true")
                print("PASS: thin strip, charts, pointer readout, retraction, quick reversal.")
                entry.click()
                expect(shell).to_have_attribute("data-state", "today")
                expect(shell).to_have_attribute("data-settled", "true")

                def refresh(value):
                    nonlocal chart
                    chart = value
                    for ws in list(peers):
                        ws.send(json.dumps(dict(type="today", data=chart)))

                from attention_check import check_charts
                check_charts(page, chart, refresh, out, rects[2])
                page.get_by_role("button", name="收起今日注意力").click()
                expect(shell).to_have_attribute("data-settled", "true")
                page.get_by_role("button", name="收起灵动岛").click()
                rects.append(capture("capsule", [198,34]))
                expect(page.locator(".summary-copy")).to_have_css("font-size", "14px")
                expect(page.locator(".summary-copy strong")).to_have_css("font-size", "16px")
                check_capsule_spacing()
                expect(page.locator(".summary-copy")).to_have_text("3个任务执行中")
                for count in (12, 100, 3):
                    update([row(i, "测试任务", "codex") for i in range(count)] if count != 3 else lines)
                    expect(page.locator(".summary-copy strong")).to_have_text(str(count))
                    check_capsule_spacing()
                page.get_by_role("button", name="展开执行中的任务").click()
                expect(shell).to_have_attribute("data-state", "expanded")
                expect(shell).to_have_attribute("data-settled", "true")
                def event():
                    now = int(time.time() * 1000)
                    return dict(id=now, ts=now, expires_at=now + 10000, sessions=3, switches=4, window_minutes=5)

                notice = page.locator(".pa-notice")
                long = [row(i, "较长的对话标题"*8, "unknown") for i in range(8)]
                update(long)
                expect(page.get_by_role("listitem")).to_have_count(8)
                expect(shell).to_have_attribute("data-state", "expanded")
                expect(shell).to_have_attribute("data-settled", "true")
                expect(shell).to_have_attribute("data-warning", "false")
                assert page.locator(".card-list").evaluate("e => e.scrollHeight > e.clientHeight")
                assert page.locator(".session-name").first.evaluate("e => e.scrollWidth > e.clientWidth")
                expect(page.locator(".tool-other")).to_have_count(8)
                entry.click()
                expect(shell).to_have_attribute("data-state", "today")
                expect(shell).to_have_attribute("data-settled", "true")
                assert notice.count() == 0
                assert page.locator(".chart-body").evaluate("e=>e.getBoundingClientRect().bottom < innerHeight-59")
                update(long, pa_alert=event(), pa_warm=True)
                expect(notice).to_be_visible()
                assert notice.evaluate("e => e.getBoundingClientRect().bottom < innerHeight")
                page.keyboard.press("Escape")
                expect(notice).to_have_count(0)
                expect(shell).to_have_attribute("data-state", "today")
                page.keyboard.press("Escape")
                expect(shell).to_have_attribute("data-state", "expanded")
                expect(shell).to_have_attribute("data-settled", "true")
                update(long, pa_alert=event(), pa_warm=True)
                expect(notice).to_be_visible()
                page.wait_for_timeout(400)
                expect(shell).to_have_attribute("data-state", "expanded")
                assert notice.evaluate("e => e.getBoundingClientRect().bottom < innerHeight")
                page.screenshot(path=out / "pa-expanded.png", omit_background=True)
                page.get_by_role("button", name="关闭注意力提醒").click()
                expect(notice).to_have_count(0)
                update([])
                expect(page.get_by_text("暂无执行中的任务")).to_be_visible()
                blank = dict(start=chart["end"], end=chart["end"], order=[], longest=None)
                chart = dict(chart, labels=[], slots=[], visits=[], bins=[],
                             periods={p: blank for p in ("all", "am", "pm")})
                for ws in list(peers):
                    ws.send(json.dumps(dict(type="today", data=chart)))
                entry.click()
                expect(page.get_by_text("今天还没有对话记录")).to_be_visible()
                expect(shell).to_have_attribute("data-settled", "true")
                page.get_by_role("button", name="收起灵动岛").click()
                expect(shell).to_have_attribute("data-state","capsule")
                expect(page.locator(".summary-copy")).to_have_text("0个任务执行中")
                update(lines, pa_alert=event(), pa_warm=True)
                expect(notice).to_be_visible()
                expect(shell).to_have_attribute("data-settled", "true")
                expect(shell).to_have_attribute("data-state", "capsule")
                page.screenshot(path=out / "pa-capsule.png", omit_background=True)
                expect(shell).to_have_attribute("data-state","attached", timeout=3500)
                expect(notice).to_be_visible()
                page.keyboard.press("Escape")
                expect(notice).to_have_count(0)
                # Four background tasks alone must never activate a PA warning.
                lines[3]["running"] = True
                update(lines)
                expect(page.locator(".summary-copy strong")).to_have_text("4")
                expect(shell).to_have_attribute("data-warning", "false")
                for quiet in (dict(paused=True), dict(muted_until=4102444800000)):
                    serial = event()
                    update(lines[:2], pa_alert=serial, pa_warm=True, **quiet)
                    expect(page.locator(".summary-copy strong")).to_have_text("2")
                    expect(notice).to_have_count(0)
                    expect(shell).to_have_attribute("data-warning", "false" if "paused" in quiet else "true")
                    update(lines, pa_alert=serial)
                    expect(page.locator(".summary-copy strong")).to_have_text("4")
                    expect(notice).to_have_count(0)
                update(lines, pa_alert=event(), pa_warm=True)
                expect(notice).to_be_visible()
                for ws in list(peers):
                    ws.close()
                expect(page.locator(".summary-copy")).to_have_text("未连接")
                expect(notice).to_have_count(0)
                initial.update(pa_alert=event(), pa_warm=True)
                expect(page.locator(".summary-copy")).to_have_text("4个任务执行中", timeout=8000)
                expect(shell).to_have_attribute("data-warning", "true")
                expect(notice).to_have_count(0)
                update(lines[:2], **initial)
                expect(page.locator(".summary-copy strong")).to_have_text("2")
                expect(notice).to_have_count(0)
                # A delayed frame still gets a full dwell, but a stale event never opens.
                expired = event()
                expired["expires_at"] = expired["ts"] - 1
                update(lines, pa_alert=expired)
                expect(page.locator(".summary-copy strong")).to_have_text("4")
                expect(notice).to_have_count(0)
                delayed = event()
                delayed["expires_at"] = delayed["ts"] + 600
                update(lines[:2], pa_alert=delayed)
                expect(notice).to_be_visible()
                page.wait_for_timeout(800)
                update(lines, pa_alert=None)
                expect(page.locator(".summary-copy strong")).to_have_text("4")
                expect(notice).to_be_visible()
                update(lines[:2], paused=True)
                expect(notice).to_have_count(0)
                page.emulate_media(reduced_motion="reduce")
                update(lines, pa_alert=event(), pa_warm=True)
                expect(notice).to_be_visible()
                expect(notice).to_have_css("animation-name", "none")
                notice.hover()
                page.get_by_role("button", name="静音 1 小时").click()
                expect(notice).to_have_count(0)
                remaining = page.evaluate("Number(localStorage.getItem('pa-muted-until')) - Date.now()")
                assert 3590000 <= remaining <= 3600000
                update(lines[:2], pa_alert=event(), pa_warm=True)
                expect(page.locator(".summary-copy strong")).to_have_text("2")
                expect(notice).to_have_count(0)
                expect(shell).to_have_attribute("data-warning", "true")
                print("PASS: chart + live list changes, empty, long list, PA bubble and escape priority.")
                print("PASS: all poses, empty, disconnect/reconnect, mute, pause and reduced motion.")
                assert not errors, errors
                print("PASS: native attached -> expanded -> capsule -> expanded. No WebView runtime errors.")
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
