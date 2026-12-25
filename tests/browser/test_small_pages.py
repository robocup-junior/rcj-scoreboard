"""Small pages whose browser rule has no view test, one flow per shared fixture.

Stages of ``test_the_dashboard_the_match_edit_form_and_the_stage_fixtures_work_in_a_browser``
(the host on one tournament): the dialog's search box (Enter does not accept), Clear on a pick list
(a native change), the top-bar jump box (popup for soccer, navigation for rescue), the dashboard
alert (earliest review first), the forfeit side's reveal, the withdraw pop-up,
the zone on a fixture card.

Also: the match panel's importance list and the referee planner's stage list draw their rows as
narrow boxes."""

from datetime import timedelta
from zoneinfo import ZoneInfo

from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from core.models import StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    TeamFactory,
)
from core.web.widgets import PickOne
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _judge_url, _run_stage
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match
from tests.browser.conftest import open_picklist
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

    # One top-bar box handles both sports: the score popup for soccer, a full judge page for rescue.
    box = page.locator("[data-kbar-input]")
    box.fill(str(smoke.matches[0].number))
    box.press("Enter")
    expect(page.locator("#match-popup .mre-row")).to_be_visible()
    page.keyboard.press("Escape")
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
    html = PickOne("Status", choices=STATUS).render("status", "a", {"id": "st"})
    mount(page, f'<form method="post">{html}</form>')
    page.evaluate(
        "window.changes = []; document.addEventListener('change', (e) =>"
        " window.changes.push(e.target.value));"
    )
    page.locator("[data-pl-pop-btn]").click()
    page.get_by_role("button", name="Clear").click()
    assert page.evaluate("window.changes") == [""]
    expect(page.locator("[data-pl-pop-btn]")).to_contain_text("Any")
