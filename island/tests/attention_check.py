"""Native pointer/keyboard checks for the linked daily view, using synthetic titles only."""
from copy import deepcopy

from playwright.sync_api import expect


def check_charts(page, sample, refresh, out, panel):
    el = page.locator
    upper, lower = el(".ribbon-cursor"), el(".switch-chart")
    read, times = el(".reading"), el(".time-axis")
    def button(text):
        return page.get_by_role("button", name=text, exact=True)

    def snap(name):
        page.screenshot(path=out / (name + ".png"), omit_background=True,
                        clip=dict(x=panel["x"]-12, y=0, width=panel["width"]+24,
                                  height=panel["y"] + panel["height"] + 14))

    def linked():
        band = el(".focus-band")
        expect(band).to_have_count(2)
        a, b = [band.nth(i).bounding_box() for i in (0, 1)]
        assert (a["x"], a["width"]) == (b["x"], b["width"])
        assert times.first.inner_text() == times.last.inner_text()
        assert el(".chart-body").evaluate("e=>e.scrollWidth<=e.clientWidth+1")

    def fit(selector):
        assert el(selector).evaluate_all(
            "els => els.length>0 && els.every(e=>e.scrollWidth <= e.clientWidth+1 && e.scrollHeight <= e.clientHeight+1)"
        ), selector

    expect(button("全天")).to_have_attribute("aria-pressed", "true")
    fit(".series, .chats, .reading, .inspect")
    expect(el(".longest")).to_contain_text("52分")
    upper.hover(position={"x": 138, "y": 10})
    expect(el(".time-tip")).to_contain_text("未记录")
    linked()
    upper.hover(position={"x": 61, "y": 12})
    linked()
    expect(el(".time-tip")).to_contain_text("测试用例")
    expect(el(".time-tip")).to_contain_text("10:30:00–10:32:00")
    expect(el(".time-tip")).to_contain_text("2分")
    tip, track = el(".time-tip").bounding_box(), upper.bounding_box()
    assert tip["y"] + tip["height"] < track["y"] and tip["y"] >= panel["y"]
    expect(read).to_contain_text("10:30–10:45")
    snap("hover")
    lower.hover(position={"x": 213, "y": 43})
    linked()
    expect(read).to_contain_text("14:15–14:30")
    expect(el(".series")).to_contain_text("切到已完成")
    expect(el(".time-tip")).to_have_count(0)
    lower.click(position={"x": 65, "y": 36})
    el(".summary").hover()
    linked()
    expect(read).to_contain_text("10:30–10:45")
    expect(el(".focus-band.pinned")).to_have_count(2)
    snap("locked")

    # While the user reads an old quarter, a fresh frame must not move it.
    changing = deepcopy(sample)
    changing["bins"][6]["running"] = 12
    changing["end"] += 120000
    changing["bins"].append(dict(peak=3, complete=1, running=2, other=1))
    for p in ("all", "pm"):
        changing["periods"][p]["end"] = changing["end"]
    refresh(changing)
    page.wait_for_timeout(150)
    expect(read).to_contain_text("执行中 6")
    assert el(".time-axis").last.inner_text().endswith("17:00")
    upper.click(position={"x": 63, "y": 10})
    expect(el(".release")).to_have_count(0)
    expect(el(".live-band")).to_have_count(2)
    lower.hover(position={"x": 65, "y": 36})
    expect(read).to_contain_text("执行中 12")
    lower.focus()
    page.keyboard.press("End")
    expect(read).to_contain_text("17:00–17:02")
    linked()
    fit(".series, .reading, .inspect")
    page.keyboard.press("Escape")
    expect(el(".release")).to_have_count(0)
    el(".summary").hover()
    expect(el(".in-progress")).to_be_visible()
    snap("live")
    refresh(sample)
    expect(el(".live-band")).to_have_count(0)
    print("PASS: bidirectional bands, precise stay tooltip, sticky selection, refreshed counts and live interval.")

    el(".longest").click()
    linked()
    expect(el(".time-tip")).to_contain_text("09:00:00–09:52:00")
    expect(el(".time-track rect[stroke='#fff']")).to_have_count(1)
    el(".longest").click()
    expect(el(".release")).to_have_count(0)
    lower.focus()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowRight")
    linked()
    expect(read).to_contain_text("09:15–09:30")
    page.keyboard.press("ArrowLeft")
    expect(read).to_contain_text("09:00–09:15")
    page.keyboard.press("Escape")
    button("上午").click()
    expect(times.first).to_contain_text("12:00")
    expect(times.first).not_to_contain_text("17:00")
    button("下午").click()
    expect(times.last).to_contain_text("12:00")
    expect(times.last).not_to_contain_text("09:00")
    expect(el(".longest")).to_contain_text("48分")
    expect(el(".chats bdi").first).to_have_text("前端布局")
    upper.hover(position={"x": 15, "y": 9})
    expect(el(".time-tip")).to_contain_text("未记录")
    linked()
    lower.hover(position={"x": 105, "y": 20})
    linked()
    expect(read).to_contain_text("13:30–13:45")
    snap("afternoon")
    assert el(".chats .dot").first.evaluate("e=>getComputedStyle(e).backgroundColor") == "rgb(238, 130, 176)"
    el(".chats button").first.hover()
    expect(el(".name-tip")).to_have_text("前端布局")
    assert el(".time-track rect[data-label='2'][opacity='1']").count() > 1
    assert el(".time-track rect[data-label='0'][opacity='1']").count() == 0
    button("全天").click()
    expect(times.first).to_contain_text("09:00")
    print("PASS: longest locator, periods, legend highlight, stable color and full name.")

    many = deepcopy(sample)
    many["labels"] = ["带空格的长标题 示例对话 " + str(i) + " · " + ("完整对话内容" * 15 if i == 0 else "同名测试") for i in range(11)]
    many["slots"] = list(range(11))
    many["periods"]["all"]["order"] = list(range(11))
    for i in range(7):
        many["visits"][i + 5][2] = 4+i
    # A one second stay is too narrow to target in the full eight hours.
    many["visits"][11][1] = many["visits"][11][0] + 1000
    refresh(many)
    expect(el(".more-chats")).to_have_text("其他 +8")
    fit(".chats, .series, .reading, .inspect")
    el(".chats button").first.hover()
    expect(el(".name-tip")).to_have_text(many["labels"][0])
    fit(".name-tip")
    assert len(set(el(".chats bdi").all_text_contents())) == 3
    assert all(el(".chats bdi").nth(i).bounding_box()["width"] >= 36 for i in range(3))
    el(".more-chats").click()
    expect(el(".chat-menu button")).to_have_count(8)
    el(".chat-menu button").last.hover()
    expect(el(".time-track rect[data-label='10'][opacity='1']")).to_have_count(1)
    snap("other")
    el(".chat-menu button").last.click()
    expect(el(".more-panel")).to_have_count(0)
    expect(el(".name-tip")).to_have_text(many["labels"][-1])
    page.keyboard.press("Escape")
    lower.click(position={"x": 65, "y": 43})
    el(".zoom").click()
    expect(el(".visit-list")).to_contain_text("1秒")
    expect(el(".visit-list")).to_contain_text("10:30:00–10:30:01")
    assert el(".visit-list").evaluate("e=>e.scrollHeight>e.clientHeight")
    assert el(".island").bounding_box() == panel
    snap("zoom")
    row = el(".visit-list button").nth(1)
    row.click()
    expect(row).to_have_attribute("aria-expanded", "true")
    expect(row).to_contain_text(many["labels"][0])
    row.click()
    button("返回总览").click()
    expect(read).to_contain_text("10:30–10:45")
    page.keyboard.press("Escape")
    el(".more-chats").click()
    page.keyboard.press("Escape")
    expect(el(".more-panel")).to_have_count(0)

    am_only = deepcopy(sample)
    # The clock is already past noon, but all activity ended in the morning.
    pm_start = sample["periods"]["pm"]["start"]
    am_only["periods"]["pm"] = dict(start=pm_start, end=sample["end"], order=[], longest=None)
    am_only["visits"] = [v for v in am_only["visits"] if v[1] <= pm_start]
    split = (pm_start - sample["start"]) // sample["step"]
    am_only["bins"][split:] = [dict(peak=0, complete=0, running=0, other=0)
                               for _ in am_only["bins"][split:]]
    refresh(am_only)
    button("下午").click()
    expect(el(".today-empty")).to_have_text("下午还没有记录")
    button("全天").click()
    lower.click(position={"x": 2, "y": 25})
    refresh(dict(sample, day=sample["day"] + 86400000))
    expect(el(".release")).to_have_count(0)
    refresh(sample)
    expect(el(".chart-body")).to_be_visible()
    lower.click(position={"x": 65, "y": 43})
    el(".zoom").click()
    el(".summary").hover()
    expect(el(".visit-list")).to_be_visible()
    snap("detail")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(el(".release")).to_have_count(0)
    print("PASS: 11 long titles, scrollable overflow, one-second drill-down, no resize, empty period and rollover.")
