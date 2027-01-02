"""Small pages whose browser rule has no view test, one flow per shared fixture.

Stages of ``test_the_dashboard_the_match_edit_form_and_the_stage_fixtures_work_in_a_browser``
(the host on one tournament): the dialog's search box (Enter does not accept), Clear on a pick list
(a native change), the top-bar jump box (match page for soccer, judge page for rescue), the dashboard
alert (earliest review first), the forfeit side's reveal, the withdraw pop-up,
the zone on a fixture card.

Also: the match panel's importance list and the referee planner's stage list draw their rows as
narrow boxes, and the Progress page's buttons fit the Action column in a 1280 px window."""

from datetime import timedelta
from zoneinfo import ZoneInfo

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import JoinLink, StageEntry
from core.tests.factories import (
    LeagueFactory,
    ShortLinkFactory,
    StageEntryFactory,
    TeamFactory,
    UserFactory,
)
from core.web.widgets import PickList
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _judge_url, _run_stage
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match
from tests.browser.conftest import open_picklist, sign_in
from tests.browser.picklist import mount, pick

STATUS = [("", "Any"), ("a", "Alpha"), ("b", "Beta")]


def _draw(field):
    """A pick list draws as a closed field with rows, and the form's CSS does not style the rows'
    boxes as text boxes."""
    button = field.locator("[data-pl-pop-btn]")
    expect(button).to_be_visible()
    button.click()
    rows = field.locator("[data-pl-row] label")
    expect(rows.first).to_be_visible()
    assert field.locator("[data-pl-row] input").first.bounding_box()["width"] < 30
    button.click()


def test_the_dashboard_the_match_edit_form_and_the_stage_fixtures_work_in_a_browser(
    host_page, live_server, smoke
):
    page, slug = host_page, smoke.tournament.slug
    # Data for every stage: a rescue run (jump), two reviewed matches (alert), a four-team stage.
    rescue_stage = _run_stage(smoke.tournament, stage_type="simulation")
    run = RescueRunFactory(stage=rescue_stage, map=None)
    second = LeagueFactory(tournament=smoke.tournament, order=smoke.league.order + 50)
    other_stage, _ = make_soccer_stage(league=second)
    later, sooner = smoke.matches[0], MatchFactory(stage=other_stage)
    for match, minutes in [(later, 45), (sooner, 15)]:
        report_match(match, 1, 0, comment="Check the bumper.")
        MatchFactory(
            stage=match.stage,
            home_team=match.home_team,
            scheduled_start=timezone.now() + timedelta(minutes=minutes),
        )
    withdraw_stage, _ = make_soccer_stage(league=smoke.league, rr_legs=1)
    for name in ("Team A", "Team B", "Team C", "Team D"):
        StageEntryFactory(stage=withdraw_stage, team=TeamFactory(league=smoke.league, name=name))

    # Enter in the search of a dialog's list does not accept the dialog.
    page.goto(reverse("tournament:dashboard", args=[slug]))
    page.wait_for_function("window.rcj && rcj.dialog")
    page.evaluate(
        "window.answer = null; rcj.dialog.ask({title: 'Move them?', action: 'Move', select:"
        " {label: 'Field', options: ['A', 'B', 'C', 'D', 'E', 'F'].map((x) => [x, 'Field ' + x])}})"
        ".then((r) => { window.answer = r; }); null"
    )
    dialog = page.locator(".rcj-dialog")
    opener = dialog.locator("[data-pl-pop-btn]")
    if opener.count():
        opener.click()
    search = dialog.get_by_role("searchbox")
    search.fill("Field C")
    search.press("Enter")
    expect(dialog).to_be_visible()
    assert page.evaluate("window.answer") is None
    dialog.locator('[data-rcj="cancel"]').click()
    expect(dialog).to_have_count(0)

    # One top-bar box handles both sports: the match page at its score for soccer, the judge page
    # for rescue.
    box = page.locator("[data-kbar-input]")
    number = smoke.matches[0].number
    # The Enter results page's own field still opens the score popup.
    page.goto(live_server.url + reverse("soccer:results_entry", kwargs={"slug": slug}))
    page.locator("#mre-jump-code").fill(str(number))
    page.locator("#mre-jump-code").press("Enter")
    expect(page.locator("#match-popup .mre-row")).to_be_visible()
    page.keyboard.press("Escape")
    box.fill(str(number))
    box.press("Enter")
    edit = reverse("soccer:match_edit", kwargs={"slug": slug, "number": number})
    home = page.locator('input[name="home_goals"]')
    expect(home).to_be_focused()
    # The fragment goes, so a form this page posts does not come back to it.
    expect(page).to_have_url(live_server.url + edit)
    expect(home).to_be_in_viewport()
    # Selected: a typed digit replaces the saved score (a number box hides its selection).
    expect(home).not_to_have_value("")
    page.keyboard.type("7")
    expect(home).to_have_value("7")
    box.fill(run.code)
    box.press("Enter")
    page.wait_for_url("**" + _judge_url(rescue_stage, run), timeout=5000)

    # The dashboard alert opens the review whose kickoff comes first (JS picks the next link
    # across to-do cards).
    page.goto(live_server.url + reverse("tournament:dashboard", kwargs={"slug": slug}))
    page.locator(".toast-item a").click()
    review = reverse("soccer:match_note_review", kwargs={"slug": slug, "number": sooner.number})
    expect(page).to_have_url(live_server.url + review)

    # The match edit form shows "Forfeit side" only while the status is Forfeited.
    page.goto(
        reverse("soccer:match_edit", kwargs={"slug": slug, "number": smoke.matches[1].number})
    )
    side = page.locator('[data-reveal-when="status"]')
    expect(side).to_be_hidden()
    status_picker = open_picklist(page, 'input[name="status"]')
    pick(status_picker, "Forfeited")
    expect(side).to_be_visible()
    expect(status_picker.locator("[data-pl-pop-btn]")).to_have_attribute("aria-expanded", "false")
    pick(status_picker, "Scheduled")
    expect(side).to_be_hidden()

    # The Fixtures page redraws its cards from the calendar's data: the time names the zone.
    placed = smoke.matches[1]
    placed.field.short_name = "F9"
    placed.field.save()
    page.goto(
        reverse(
            "tournament:entry_list",
            kwargs={"slug": slug, "abbrev": smoke.league.abbrev, "pk": placed.stage.pk},
        )
    )
    local = placed.scheduled_start.astimezone(ZoneInfo(smoke.tournament.timezone))
    card = page.locator(f'[data-match="{placed.pk}"] [data-where]')
    expect(card).to_have_text(f"{local:%a %H:%M %Z} F9")

    # Withdraw on a stage's Fixtures page asks in a pop-up; Cancel changes nothing, the pop-up's
    # Withdraw withdraws the team and comes back to the Fixtures page.
    kw = {"slug": slug, "abbrev": smoke.league.abbrev, "pk": withdraw_stage.pk}
    fixtures = reverse("tournament:entry_list", kwargs=kw)
    entry = withdraw_stage.entries.get(team__name="Team A")
    withdraw = reverse("tournament:entry_withdraw", kwargs={**kw, "eid": entry.pk})
    page.goto(fixtures)
    page.wait_for_function("window.rcj && rcj.dialog")
    link = page.locator(f'a[data-withdraw-popup][href="{withdraw}"]').first
    link.click()
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Team A")
    dialog.locator('[data-rcj="cancel"]').click()
    expect(dialog).to_have_count(0)
    assert page.url.endswith(fixtures)
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ACTIVE
    link.click()
    dialog.locator('[data-rcj="action"]').click()
    page.wait_for_url(f"**{fixtures}")
    expect(page.locator(f'a[data-withdraw-popup][href="{withdraw}"]')).to_have_count(0)
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.WITHDRAWN

    # The calendar's match panel and the referee planner draw their pick lists as closed fields.
    calendar = reverse("tournament:calendar", kwargs={"slug": slug})
    page.goto(f"{calendar}?select=match:{smoke.matches[2].pk}")
    _draw(page.locator("[data-mp-importance] [data-pl-popover]"))
    page.goto(reverse("soccer:referee_plan", kwargs={"slug": slug}))
    _draw(page.locator("[data-pl-popover]").filter(has=page.locator('input[name="stage"]')))

    # Clear on a single pick list fires a native change for scripts that save on it (bare page).
    html = PickList(choices=STATUS, single=True, label="Status").render("status", "a", {"id": "st"})
    mount(page, f'<form method="post">{html}</form>')
    page.evaluate(
        "window.changes = []; document.addEventListener('change', (e) =>"
        " window.changes.push(e.target.value));"
    )
    page.locator("[data-pl-pop-btn]").click()
    page.get_by_role("button", name="Clear").click()
    assert page.evaluate("window.changes") == [""]
    expect(page.locator("[data-pl-pop-btn]")).to_contain_text("Any")


def _open_short_links(page, context, live_server):
    link = ShortLinkFactory(code="rules")
    sign_in(context, live_server, UserFactory(is_superuser=True, is_staff=True))
    page.goto(reverse("core:shortlink_list"))
    return page.get_by_role("row", name=link.name, exact=False).locator("button[data-copy-text]")


def test_a_failed_join_link_copy_selects_the_url_and_short_link_copy_restores_its_label(
    host_page, context, live_server, smoke
):
    page = host_page
    # One clipboard stub that fails once ``window.denyCopy`` is set.
    page.add_init_script(
        """
        window.denyCopy = true;
        Object.defineProperty(navigator, "clipboard", {
          value: {writeText: async (text) => {
            if (window.denyCopy) throw new DOMException("Denied", "NotAllowedError");
            window.copiedText = text;
          }},
        });
        """
    )
    page.clock.install()
    link = JoinLink.create_for(smoke.tournament, label="Help out")
    page.goto(
        reverse("tournament:join_link_edit", kwargs={"slug": smoke.tournament.slug, "pk": link.pk})
    )
    button = page.locator(f'[data-copy-target="join-url-{link.pk}"]')
    field = page.get_by_role("textbox", name="Help out")
    expect(button).to_be_visible()
    button.click()
    expect(field).to_be_focused()
    assert field.evaluate("field => [field.selectionStart, field.selectionEnd]") == [
        0,
        len(field.input_value()),
    ]

    # Short links (as a superuser): a repeated copy restores the original label.
    button = _open_short_links(page, context, live_server)
    page.evaluate("window.denyCopy = false")
    button.click()
    expect(button).to_have_text("Copied")
    button.click()
    assert page.evaluate("window.copiedText") == f"{live_server.url}/s/rules/"
    page.clock.fast_forward(2500)
    expect(button).to_have_text("Copy", timeout=1000)
    # ... and a failed copy reports the failure.
    page.evaluate("window.denyCopy = true")
    button.click()
    expect(button).to_have_text("Couldn't copy", timeout=1000)


def test_the_progress_page_s_buttons_fit_the_action_column_at_1280_px(host_page, smoke):
    """The table's columns have fixed widths, so a button wider than its column is cut off."""
    kwargs = {"slug": smoke.tournament.slug, "abbrev": smoke.league.abbrev, "pk": smoke.stage.pk}
    host_page.goto(reverse("soccer:stage_progress", kwargs=kwargs))
    assert host_page.viewport_size["width"] == 1280
    cell = host_page.locator(".progress-table td.progress-action").first
    buttons = cell.locator("a.btn")
    expect(buttons).to_have_text(["Schedule", "Open"])
    edge = cell.bounding_box()
    for index in range(2):
        box = buttons.nth(index).bounding_box()
        assert edge["x"] <= box["x"] and box["x"] + box["width"] <= edge["x"] + edge["width"]


URL = "/tournaments/new/"


def _page(browser, live_server, user, zone):
    context = browser.new_context(base_url=live_server.url, timezone_id=zone)
    context.set_default_timeout(10_000)
    sign_in(context, live_server, user)
    return context, context.new_page()


def _zone(page):
    return page.locator("[data-pl-popover]").filter(has=page.locator('input[name="timezone"]'))


def test_fresh_form_preselects_the_browser_zone_and_a_re_render_keeps_the_posted_one(
    browser, live_server, admin_user
):
    context, page = _page(browser, live_server, admin_user, "America/New_York")
    try:
        page.goto(URL)
        expect(_zone(page).locator("[data-pl-pop-btn]")).to_have_text("America/New_York")
        # A re-render keeps the user's pick: a zone other than the browser's survives a failed post.
        zone = _zone(page)
        zone.locator("[data-pl-pop-btn]").click()
        zone.get_by_role("searchbox").fill("Tokyo")
        zone.get_by_text("Asia/Tokyo", exact=True).click()
        page.locator(
            "main form button.btn-primary, .page form button.btn-primary"
        ).click()  # empty name: the form re-renders
        page.wait_for_load_state()
        expect(_zone(page).locator("[data-pl-pop-btn]")).to_have_text("Asia/Tokyo")
    finally:
        context.close()
