from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from agentctl_core.testing import browser
from playwright.sync_api import expect

pytestmark = pytest.mark.e2e


# A program with an answer that shows every part of the sheet.
MEETINGS = """
import json, sys

json.loads(sys.stdin.readline())
answer = {"ok": True, "v": 1}
if sys.argv[-1] == "describe":
    answer.update(contract="1.0", program={"name": "demo", "version": "1"}, verbs={"ask": {}})
else:
    answer.update(
        conversation="c-9",
        reply="Today you have two meetings:\\n10:00 demo-project review\\n14:00 call with alice"
        "\\n\\nNothing else is due.",
        actions=[{"name": "cal.list", "status": "ok", "ms": 140}],
        pending=[{"id": "j-1", "label": "weekly summary"}],
        warnings=["One calendar did not answer."],
    )
print(json.dumps(answer))
"""


def sheet(page):
    return page.locator("dialog.sheet[open]")


def by_palette(page, words):
    page.keyboard.press(":")
    page.locator("dialog.palette input").fill(words)
    page.keyboard.press("Enter")
    expect(sheet(page)).to_be_visible()


def test_the_palette_and_a_follow_up(app, open_page):
    with open_page() as page:
        by_palette(page, "ask hello")
        box = sheet(page).get_by_role("textbox", name="Message")
        expect(box).to_have_value("hello")
        assert [c["verb"] for c in app.bridge.calls()] == ["describe"]  # not sent yet
        sheet(page).get_by_role("button", name="Send").click()
        expect(sheet(page).locator(".cb-waiting")).to_be_visible()
        expect(sheet(page).locator(".cb-reply")).to_have_text("echo: hello")
        expect(box).to_have_value("")
        box.fill("and <b>then</b>")
        box.press("Control+Enter")
        expect(sheet(page).locator(".cb-reply")).to_have_text("echo: and <b>then</b>")
        asked = [c["request"]["params"] for c in app.bridge.calls() if c["verb"] == "ask"]
        assert asked[1]["conversation"] == "c-1"
        sheet(page).get_by_role("checkbox").check()
        box.fill("x")
        box.press("Control+Enter")
        expect(sheet(page).locator(".cb-reply")).to_have_text("echo: x")
        expect(sheet(page).get_by_role("checkbox")).not_to_be_checked()
        asked = [c["request"]["params"] for c in app.bridge.calls() if c["verb"] == "ask"]
        assert asked[2]["new"] is True and "conversation" not in asked[2]


def test_a_finger_reaches_the_palette_word(open_page):
    with open_page(browser.PHONE) as page:
        page.locator('.ribbon [data-slot="more"]').tap()
        page.get_by_role("dialog", name="More").get_by_role("button", name="Commands").tap()
        page.locator("dialog.palette input").fill("ask hello")
        page.locator("dialog.palette").get_by_role("option").first.tap()
        expect(sheet(page).get_by_role("textbox", name="Message")).to_have_value("hello")


def test_keyboard_only_and_an_error(app, open_page):
    app.bridge.mode("ask", "fail:unsupported")
    with open_page() as page:
        by_palette(page, "ask why")
        page.keyboard.press("Control+Enter")
        expect(sheet(page).locator(".cb-error")).to_have_text("Your assistant does not offer this.")
        page.keyboard.press("Escape")
        expect(sheet(page)).to_have_count(0)


def test_ask_about_an_agent(app, open_page):
    with open_page() as page:
        card = page.locator(".list .card").first
        card.click(button="right")
        page.get_by_role("menuitem", name="Ask about this agent", exact=True).click()
        expect(sheet(page).locator(".cb-about")).to_have_text(re.compile(r"^About \S"))
        box = sheet(page).get_by_role("textbox", name="Message")
        expect(box).to_have_value("")
        box.fill("what is it doing")
        with page.expect_response("**/api/x/command-bridge/ask/*") as polled:
            box.press("Control+Enter")
        assert "context" not in polled.value.text()
        expect(sheet(page).locator(".cb-reply")).to_contain_text("echo: what is it doing")
        [context] = app.bridge.calls()[-1]["request"]["params"]["context"]
        assert context["kind"] == "agent"


def test_nothing_when_the_program_has_no_ask(app, open_page):
    app.bridge.hide("ask")
    with open_page() as page:
        page.keyboard.press(":")
        page.locator("dialog.palette input").fill("ask")
        expect(page.locator(".palette-word", has_text="ask")).to_have_count(0)
        page.keyboard.press("Escape")
        page.locator(".list .card").first.click(button="right")
        expect(page.get_by_role("menuitem").first).to_be_visible()
        expect(page.get_by_role("menuitem", name="Ask about this agent")).to_have_count(0)


@pytest.mark.parametrize("program", [MEETINGS], ids=[""])
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("name", ["desktop", "phone"])
def test_screenshots(app, open_page, tmp_path, name, theme):
    shots = Path(os.environ.get("ACTL_SHOTS") or tmp_path)
    shots.mkdir(parents=True, exist_ok=True)
    size = browser.PHONE if name == "phone" else browser.DESKTOP
    with open_page(size, theme) as page:
        card = page.locator(".list .card").first
        if name == "phone":
            box_ = card.bounding_box()
            session = page.context.new_cdp_session(page)
            point = {"x": box_["x"] + 40, "y": box_["y"] + box_["height"] / 2}
            session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
            page.wait_for_timeout(700)
            session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        else:
            card.click(button="right")
        page.get_by_role("menuitem", name="Ask about this agent", exact=True).click()
        box = sheet(page).get_by_role("textbox", name="Message")
        box.fill("what is on today")
        sheet(page).get_by_role("button", name="Send").click()
        expect(sheet(page).locator(".cb-reply")).to_contain_text("two meetings")
        box.fill("and tomorrow?")
        page.screenshot(path=shots / f"sheet-{name}-{theme}.png")
