"""The judge pages' JavaScript: taps on the map, the server's number, what a reload keeps, a blocked
start check, and the layout on a tablet and a phone. What the server does with a log is tested
beside the views (rescue/tests/test_judge_views.py); nothing here checks a score by itself."""

import re

import pytest
from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from rescue.judge.perfect import maximum_score
from rescue.models import RescueRun
from rescue.rules.service import rule_set_for, time_limit
from rescue.tests.judge_views_helpers import JudgedRun, judge_url, saved
from rescue.tests.line_map_helpers import line_doc

#: What the judge has entered when a test starts: the checks done, the clock not started.
FRESH = {
    "v": 2,
    "start": {"checks": {"name": "ok", "team": "ok", "robot": "ok"}},
    "clock": {},
    "inputs": {},
    "controls": {},
    "events": [],
}


@pytest.fixture
def judged(db, context, live_server):
    """A Line run (the map with two checkpoints) with the judge's page signed in."""
    world = JudgedRun(Client())
    cookie = world.client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    return world


def dead_end_map(world):
    """The route runs out to a dead end and back: the speed bump is passed in two directions."""
    world.map.definition = {
        **line_doc(["h* h h dead_w"], {(1, 0): {"speedbump": 1}}),
        "name": "Dead end",
        "finished": True,
    }
    world.map.save()


def open_page(page, world, name):
    page.goto(judge_url(name, world.stage, world.run))
    expect(page.locator("#judge-app .rj")).to_be_visible()


def score(page):
    return page.locator("[data-score]").first


def settled(page):
    """The server's number, once it has answered (not "…" or the dash)."""
    expect(score(page)).to_have_text(re.compile(r"^-?\d+$"))
    return score(page).inner_text()


def test_a_tap_per_passage_direction_is_undone_and_a_reload_keeps_the_entries(page, judged):
    dead_end_map(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    chips = page.locator(".rj-chip", has_text="Speed bump")
    expect(chips).to_have_count(2)  # out to the dead end and back: one tap per direction

    chips.nth(0).click()
    chips.nth(1).click()
    expect(chips.nth(0)).to_have_attribute("aria-pressed", "true")
    expect(chips.nth(1)).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name=re.compile("Undo: Speed bump")).click()
    expect(chips.nth(1)).to_have_attribute("aria-pressed", "false")
    expect(chips.nth(0)).to_have_attribute("aria-pressed", "true")

    settled(page)
    page.reload()
    expect(page.locator(".rj-chip", has_text="Speed bump").nth(0)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.locator(".rj-chip", has_text="Speed bump").nth(1)).to_have_attribute(
        "aria-pressed", "false"
    )


def test_the_tablets_copy_does_not_come_back_when_staff_reset_the_run(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.get_by_role("button", name="✓ Yes").first.click()
    sync = page.locator(".rj-sync")
    expect(sync).to_have_class(
        re.compile("ok")
    )  # the server has it: only the tablet's copy is left
    # someone else finished the run and staff reset it to Not started: the server's draft is empty
    run = judged.refresh()
    run.status, run.judge_log = RescueRun.Status.PENDING, {}
    run.save()

    open_page(page, judged, "start")  # the tablet's copy has the checks done; the server's is empty
    expect(page.get_by_role("button", name="Confirm all")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("start scoring"))).to_be_disabled()


def server_number(judged, **inputs):
    """What the server says for a log that holds ``inputs`` (the rules decide, not the page)."""
    log = {**FRESH, "inputs": inputs}
    return str(judged.post("preview", {"log": log}).json()["score"])


def test_checkpoint_not_reached_raises_the_lack_of_progress_and_reached_takes_it_back(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    before = settled(page)
    assert before == server_number(judged)
    stepper = page.locator(".rj-section .rj-stepper").first
    expect(stepper.get_by_role("button", name="One more")).to_be_enabled()

    page.get_by_role("button", name="✕ No").click()
    expect(page.get_by_text("Robot moved on to the next checkpoint")).to_be_visible()
    # the starter's rule raises the stretch's lack of progress to at least 3: shown, with the reason
    expect(stepper.locator(".rj-n")).to_have_text("3")
    expect(stepper.get_by_role("button", name="One less")).to_be_disabled()
    expect(page.get_by_text("At least 3 because the checkpoint was not reached")).to_be_visible()
    expect(score(page)).to_have_text(server_number(judged, in_stretches={"cp:1": {"lop": 3}}))
    assert score(page).inner_text() != before

    page.get_by_role("button", name="✓ Yes").first.click()
    expect(stepper.locator(".rj-n")).to_have_text("0")  # Yes moved on to stretch 2; it is open
    page.get_by_role("button", name="Stretch 1").click()
    expect(page.locator(".rj-section .rj-stepper .rj-n").first).to_have_text("0")
    expect(stepper.get_by_role("button", name="One more")).to_be_disabled()  # Yes made it final
    expect(page.get_by_text("Final: the checkpoint was reached")).to_be_visible()
    expect(score(page)).to_have_text(before)


def test_under_an_at_least_rule_a_tap_moves_on_from_the_raised_number(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    stepper = page.locator(".rj-section .rj-stepper").first
    page.get_by_role("button", name="✕ No").click()
    expect(stepper.locator(".rj-n")).to_have_text("3")
    stepper.get_by_role("button", name="One more").click()  # more than the floor stays entered
    expect(stepper.locator(".rj-n")).to_have_text("4")
    expect(score(page)).to_have_text(server_number(judged, in_stretches={"cp:1": {"lop": 4}}))
    stepper.get_by_role("button", name="One less").click()
    expect(stepper.locator(".rj-n")).to_have_text("3")
    expect(stepper.get_by_role("button", name="One less")).to_be_disabled()


def test_tick_everything_scores_the_maximum_the_rules_give_the_map(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.get_by_role("button", name="Tick everything").click()
    page.get_by_role("dialog").get_by_role("button", name="Tick everything").click()
    best = maximum_score(rule_set_for(judged.stage), judged.map.definition)["score"]
    expect(score(page)).to_have_text(str(best))


def test_a_check_that_is_not_correct_blocks_the_run_until_it_is_fixed(page, judged):
    open_page(page, judged, "start")
    advance = page.get_by_role("button", name=re.compile("start scoring"))
    page.get_by_role("button", name="Confirm all").click()
    expect(advance).to_be_enabled()

    page.get_by_role("button", name="Undo").first.click()
    page.get_by_role("button", name="Not correct…").first.click()
    page.get_by_role("button", name=re.compile("different from the team")).click()
    expect(page.get_by_text("The run is blocked")).to_be_visible()
    expect(advance).to_be_disabled()


@pytest.mark.parametrize(
    ("size", "name"),
    [({"width": 1280, "height": 800}, "tablet"), ({"width": 390, "height": 844}, "phone")],
)
def test_the_pages_fit_the_screen_and_every_target_is_big_enough(page, judged, size, name):
    judged.started(FRESH)
    page.set_viewport_size(size)
    for page_name in ("start", "scoring", "review"):
        open_page(page, judged, page_name)
        page.wait_for_timeout(300)
        wide = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert wide <= 0, f"{name} {page_name}: the page scrolls sideways by {wide}px"
        small = page.evaluate(
            """() => [...document.querySelectorAll('#judge-app button, #judge-app a.rj-btn')]
              .filter((n) => n.offsetParent !== null)
              .map((n) => [n.textContent.trim().slice(0, 30), n.getBoundingClientRect().height])
              .filter(([, h]) => h < 47.5)"""
        )
        assert small == [], f"{name} {page_name}: targets under 48px: {small}"


def test_design_mode_regions_are_buttons_that_choose_and_move_with_the_arrow_keys(page, judged):
    """The designer draws the same renderer in design mode: every region is one Tab stop of
    focusable buttons with a data-sel, the arrow keys move between them, Enter chooses."""
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    page.evaluate(
        """() => {
          const holder = document.createElement('div');
          holder.id = 'design-holder';
          document.body.prepend(holder);
          window.chosen = [];
          const bundle = JSON.parse(document.getElementById('judge-bundle').textContent);
          delete bundle.run;
          window.designView = RCJJudge.Renderer.create(holder, {
            bundle, mode: 'design', device: 'land', onSelect: (s) => { window.chosen.push(s); window.designView.setSelection(s); },
          });
          window.designView.setPage('scoring');
        }"""
    )
    regions = page.locator("#design-holder [data-sel]")
    assert regions.count() > 8
    roles = page.evaluate(
        """() => [...document.querySelectorAll('#design-holder [data-sel]')]
          .filter((n) => !n.matches('button')).map((n) => n.getAttribute('role'))"""
    )
    assert set(roles) == {"button"}
    assert page.locator("#design-holder [data-sel][tabindex='0']").count() == 1  # one Tab stop

    first = regions.first
    first.focus()
    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.dataset.sel") != first.get_attribute("data-sel")
    page.keyboard.press("Enter")
    chosen = page.evaluate("window.chosen")
    assert chosen and {"t", "id"} <= set(chosen[-1])
    expect(page.locator("#design-holder .is-selected")).to_have_count(1)
    page.keyboard.press("Escape")
    assert page.evaluate("window.chosen.at(-1)") is None


def test_no_show_asks_first_and_then_locks_the_run_with_the_limit_as_its_time(page, judged):
    open_page(page, judged, "start")
    page.get_by_role("button", name="No show").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Mark No show?")
    dialog.get_by_role("button", name="Cancel").click()
    assert judged.refresh().status == RescueRun.Status.PENDING  # a refusal changes nothing

    page.get_by_role("button", name="No show").click()
    page.get_by_role("dialog").get_by_role("button", name="Mark No show").click()
    page.wait_for_url(lambda url: "/judge/start/" not in url, timeout=10000)
    run = judged.refresh()
    assert run.status == RescueRun.Status.NO_SHOW and run.score == 0
    assert run.time_seconds == time_limit(run.stage_id)


def test_the_scoring_page_offers_start_clock_until_it_runs_and_asks_first(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    start = page.get_by_role("button", name="Start clock")
    expect(start).to_be_visible()
    start.click()
    page.get_by_role("dialog").get_by_role("button", name="Not yet").click()
    expect(start).to_be_visible()  # a refusal starts nothing

    start.click()
    page.get_by_role("dialog").get_by_role("button", name="Start clock").click()
    expect(page.get_by_role("button", name="Start clock")).to_have_count(0)
    expect(page.get_by_text(re.compile(r"Saved"))).to_be_visible()
    for _ in range(40):  # the draft goes out about a second after the tap
        if saved(judged.refresh()).get("clock", {}).get("started_ms"):
            break
        page.wait_for_timeout(250)
    assert saved(judged.refresh())["clock"]["started_ms"]
