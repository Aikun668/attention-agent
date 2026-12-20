"""Interactive preview acceptance in the packaged, isolated WebView2 window."""
import base64
import ctypes
from ctypes import wintypes
import json
from statistics import median


# Observe rendered frames at display cadence. No clock overrides or time scaling.
OBSERVE = """() => {
    const el = document.querySelector('.island');
    const icon = el.querySelector('.mascot');
    const samples = window.samples = [];
    let forcedDock = false;
    window.addEventListener('keydown', e => {
        if (e.key === 'Escape' && el.dataset.state === 'capsule') forcedDock = true;
    }, true);
    function sample(t) {
        const box = el.getBoundingClientRect();
        const pet = icon.getBoundingClientRect();
        const skin = el.querySelector('#shape');
        const uncovered = [...el.querySelectorAll('.card-row')].some(row => {
            if (Number(row.style.opacity) < .25) return false;
            const r = row.getBoundingClientRect();
            return ![r.x + 1, r.right - 1].every(x =>
                skin.isPointInFill(new DOMPoint(x - box.x, r.y + 21 - box.y)));
        });
        samples.push({t, state: el.dataset.state, settled: el.dataset.settled === "true",
            warning: el.dataset.warning === "true", center: box.x + box.width/2 - innerWidth/2,
            top: box.y, w: box.width, h: box.height, x: pet.x, y: pet.y, iconWidth: pet.width,
            forcedDock, uncovered, sameIcon: el.querySelector('.mascot') === icon});
        if (el.dataset.state === 'attached') forcedDock = false;
        window.sampling = requestAnimationFrame(sample);
    }
    window.sampling = requestAnimationFrame(sample);
}"""


def hit_test(pid, page, expected):
    """Probe the visible area and the free desktop underneath without clicking it."""
    ui = ctypes.windll.user32
    scale = page.evaluate("devicePixelRatio")
    origin = page.evaluate("[screenX + innerWidth / 2, screenY]")

    def inside(y):
        pt = wintypes.POINT(round(origin[0] * scale), round((origin[1] + y) * scale))
        root = ui.GetAncestor(ui.WindowFromPoint(pt), 2)
        owner = wintypes.DWORD()
        ui.GetWindowThreadProcessId(root, ctypes.byref(owner))
        return owner.value == pid

    assert inside(24), ("island missed at center", origin, scale)
    assert inside(95) == expected, ("wrong desktop hit area", expected, origin, scale)


def check_motion(page, pid, out, record, set_count=None):
    def wait(state, settled=True):
        page.wait_for_function("""([state, settled]) => {
            const d = document.querySelector('.island').dataset;
            return d.state === state && (d.settled === 'true') === settled;
        }""", arg=[state, settled])
        if settled:
            assert page.locator(".summary").evaluate("b => getComputedStyle(b).outlineStyle") == "none"

    cx = page.evaluate("innerWidth/2")

    def click(button="left"):
        page.mouse.click(cx, 23, button=button)

    def reset_count():
        if set_count:
            set_count(3)
        page.wait_for_function("document.querySelector('.summary-copy strong')?.innerText === '3'")

    def trigger():
        if set_count:
            set_count(4)
        else:
            click("right")

    hit_test(pid, page, True)
    page.evaluate(OBSERVE)
    click()
    wait("capsule")
    hit_test(pid, page, False)
    wait("attached")
    hit_test(pid, page, False)
    # Click the chevron, then trigger 3 -> 4 over the isolated socket or
    # let the standalone demo's example fire.
    page.mouse.click(cx + 90, 22)
    wait("expanded")
    page.keyboard.press("Escape")
    wait("capsule")
    wait("attached")
    if set_count:
        trigger()
    wait("capsule")
    assert page.locator(".summary-copy strong").inner_text() == "4"
    assert page.locator(".island").get_attribute("data-warning") == "true"
    page.screenshot(path=out / "alert.png", omit_background=True)
    wait("attached")
    if set_count:
        set_count(5)
        page.wait_for_function("document.querySelector('.summary-copy strong')?.innerText === '5'")
        assert page.locator(".island").get_attribute("data-state") == "attached"
    reset_count()
    trigger()
    wait("capsule")
    click()
    wait("expanded")
    assert page.get_by_role("listitem").count() == 4
    page.wait_for_timeout(5200)
    assert page.locator(".island").get_attribute("data-state") == "expanded"

    for _ in range(3):
        click()
        page.wait_for_function("document.querySelector('.island').offsetHeight < 150")
        wait("capsule", False)
        click()
        wait("expanded")
    page.mouse.click(cx + 124, 28)
    wait("capsule")
    page.keyboard.press("Escape")
    wait("attached", False)
    page.wait_for_function("document.querySelector('.island').offsetWidth > 221")
    click()
    wait("expanded")
    click()
    wait("capsule")
    click()
    wait("expanded")
    frames = page.evaluate("() => { cancelAnimationFrame(window.sampling); return window.samples }")
    (out / "frames.json").write_text(json.dumps(frames))
    analyse(frames)
    if record:
        record_motion(page, out, click, wait, trigger, reset_count)
    page.emulate_media(reduced_motion="reduce")
    page.reload()
    wait("attached")
    click()
    wait("expanded")
    click()
    wait("capsule")
    page.keyboard.press("Escape")
    wait("attached")


def analyse(frames):
    assert all(f["sameIcon"] and abs(f["center"]) < 0.05 for f in frames)
    assert all(f["iconWidth"] == 28 for f in frames), "mascot resized during a transition"
    outside = [f for f in frames if f["uncovered"]]
    assert not outside, outside[:2]
    # v2 allows up to one logical pixel of compression on landing.
    assert all(0 <= f["top"] <= 10.1 and 33 <= f["h"] <= 220 and 197 <= f["w"] <= 311 for f in frames)
    changes = []
    for i, f in enumerate(frames):
        if i and f["state"] != frames[i - 1]["state"]:
            changes.append(i)
    assert len(changes) >= 19, changes
    auto = []
    for a, b in zip(changes, changes[1:] + [len(frames)]):
        part = frames[a:b]
        finish = next((j for j, f in enumerate(part) if f["settled"]), None)
        active = part if finish is None else part[:finish + 1]
        gaps = [round(y["t"] - x["t"], 2) for x, y in zip(active, active[1:])]
        first = part[0]
        span = round(active[-1]["t"] - first["t"])
        print(f'{first["state"]:9} {span:4} ms, {len(active):2} samples, '
              f'interval median/max {median(gaps) if gaps else 0}/{max(gaps, default=0)} ms',
              'reversed' if finish is None else '')
        if first["state"] == "capsule" and finish is not None and b < len(frames) and frames[b]["state"] == "attached":
            dwell = frames[b]["t"] - part[finish]["t"]
            if frames[b]["forcedDock"]:
                assert dwell < 500
                continue
            print("  settled dwell", round(dwell))
            auto.append(first["warning"])
            assert abs(dwell - (5000 if first["warning"] else 2000)) < 140, dwell
    assert auto == [False, False, True], auto


def record_motion(page, out, click, wait, trigger, reset_count):
    capture = page.context.new_cdp_session(page)
    frames = []

    def receive(event):
        frames.append((event["metadata"]["timestamp"], event["data"]))
        capture.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

    click()
    wait("capsule")
    wait("attached")
    reset_count()
    page.wait_for_timeout(2300)
    capture.on("Page.screencastFrame", receive)
    capture.send("Page.startScreencast", {"format": "png", "everyNthFrame": 1})
    page.wait_for_timeout(650)
    click()
    wait("expanded")
    page.wait_for_timeout(800)
    click()
    wait("capsule")
    wait("attached")
    page.wait_for_timeout(500)
    trigger()
    wait("capsule")
    page.wait_for_timeout(1550)
    click()
    wait("expanded")
    page.wait_for_timeout(500)
    click()
    wait("capsule")
    wait("attached")
    page.wait_for_timeout(2000)
    reset_count()
    page.wait_for_timeout(400)
    capture.send("Page.stopScreencast")
    # WebView2 can deliver adjacent frames out of order during an alert.
    frames.sort(key=lambda frame: frame[0])
    folder = out / "record"
    folder.mkdir(exist_ok=True)
    for i, (timestamp, data) in enumerate(frames):
        (folder / f"{i:04d}.png").write_bytes(base64.b64decode(data))
    (folder / "time.json").write_text(json.dumps([t for t, _ in frames]))
    print(f"Recorded {len(frames)} WebView frames")
