"""People: click-through flows for the volunteer form, Volunteer applications, Everyone, Join
links, Roles and the standalone / slot manager setting; plus the W3-E1 checks."""

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.people.join_links import ensure_default_join_links
from core.people.join_summary import SENTENCES
from core.people.models import Person
from core.people.service import give_role, permission_role, referee_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
)
from core.tests.volunteer_form_helpers import with_profile
from soccer.tests.factories import RefereeFactory
from tests.browser.conftest import open_picklist, sign_in
from tests.browser.picklist import pick


def _sign_in(context, live_server, user):
    """Swap the browser's session for ``user``'s."""
    context.clear_cookies()
    sign_in(context, live_server, user)


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _open_for_applications(tournament):
    tournament.is_public = True
    tournament.accept_volunteer_requests = True
    tournament.save()
    tournament.default_roles.clear()  # the picker then starts from the wishes alone


def _sidebar(page):
    return page.get_by_role("complementary", name="Primary navigation")


def _confirm_dialog(page):
    page.locator('.rcj-dialog [data-rcj="action"]').click()


@pytest.mark.ledger("VA-02", "WORD-1", "FU2-Q1", "FU2-Q2")
def test_ck_vol_52_apply_ranked_then_accept_and_send_to_a_league(page, context, live_server, smoke):
    """The JS of the flow: the roles following the leagues, ranking wishes, the closed pick
    lists of the referee card and of the league dialog. What the server decides is in
    core/tests/test_volunteer_approval.py and core/tests/test_volunteer_groups.py."""
    tournament = smoke.tournament
    tournament.committees_accept = True
    tournament.save(update_fields=["committees_accept"])
    _open_for_applications(tournament)
    RoleFactory(tournament=tournament, league=None, name="Runner")
    applicant = with_profile(UserFactory(first_name="Vera", last_name="Newcomer"))

    _sign_in(context, live_server, applicant)
    page.goto(_url("volunteer_form", tournament))
    # Only the roles of the leagues picked first are offered.
    expect(page.get_by_role("button", name="Add Runner", exact=True)).to_be_hidden()
    leagues = page.locator("#id_preferred_groups")
    pick(leagues, "Smoke League")
    pick(leagues, "General Volunteers")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Add Runner", exact=True).click()
    page.get_by_role("button", name="Add Soccer: Referee", exact=True).click()
    page.get_by_role("button", name="Move Soccer: Referee up", exact=True).click()
    # The referee card asks for a league (a closed pick list).
    open_picklist(page, 'input[name="leagues"]')
    page.locator('input[name="leagues"]').check()
    page.keyboard.press("Escape")
    page.locator('[name="motivation"]').fill("To give something back.")
    page.get_by_label("I have read and accept the privacy notice", exact=True).check()
    page.get_by_role("button", name="Send application", exact=True).click()
    expect(page.locator("[data-waiting]")).to_be_visible()

    LeagueFactory(tournament=tournament, name="Second League", league_type="rescue")
    _sign_in(context, live_server, smoke.host)
    page.goto(_url("applications", tournament))
    expect(
        _sidebar(page)
        .get_by_role("link", name="Volunteer applications")
        .locator('[title="Waiting for approval (1)"]')
    ).to_be_visible()
    row = page.get_by_role("row").filter(has_text="Vera Newcomer")
    # The steps of the application's pop-up open over it.
    row.get_by_role("button", name="Full application", exact=True).click()
    popup = page.get_by_role("dialog", name="Vera Newcomer", exact=True)
    popup.get_by_role("button", name="Accept & send to league", exact=True).click()
    dialog = page.get_by_role("dialog", name="Send to a league committee: Vera Newcomer")
    open_picklist(dialog, 'input[name="group"]')
    # Escape closes the pick list, not the dialog.
    page.keyboard.press("Escape")
    expect(dialog.locator("[data-pl-pop-panel]")).to_be_hidden()
    expect(dialog.get_by_label("Smoke League", exact=True)).to_be_checked()  # their first league
    # A click on a league's name picks it, in a dialog too.
    for name in ("Second League", "Smoke League"):
        open_picklist(dialog, 'input[name="group"]')
        dialog.locator("label.form-check-label", has_text=name).click()
        expect(dialog.get_by_label(name, exact=True)).to_be_checked()
    dialog.get_by_role("button", name="Accept & send", exact=True).click()
    expect(page.get_by_role("link", name="With a league committee (1)")).to_be_visible()
    person = Person.objects.get(user=applicant)
    assert (person.status, person.group_league) == (Person.Status.APPLIED, smoke.league)

    # A step that asks first sends its decision after the confirmation.
    page.get_by_role("link", name="With a league committee (1)").click()
    row.get_by_role("button", name="Deny", exact=True).click()
    page.locator('.rcj-dialog [data-rcj="action"]').click()
    expect(page.get_by_role("heading", name="Send the rejection email")).to_be_visible()


@pytest.mark.console_errors_ok("each refused save answers 400, which the browser logs")
def test_everyone_refuses_the_last_referee_role_and_saves_a_tick_in_both_layouts(host_page, smoke):
    """Everyone refuses to take the last referee role (the person's page asks first): the row
    goes back to its saved state, in the table and in the grid; a ticked role saves inline. In
    the table the box comes from the page's list of roles when the picker opens, and a row whose
    picker stays closed keeps its roles when its league is changed."""
    tournament = smoke.tournament
    inspector = permission_role(tournament, "soccer.inspector")
    role = referee_role(tournament)
    referee = RefereeFactory(
        tournament=tournament,
        person__first_name="Rita",
        person__last_name="Whistle",
        person__league_type="soccer",
        person__status=Person.Status.APPROVED,
    )
    give_role(referee.person, role)
    judge = permission_role(tournament, "rescue.judge")
    ada = PersonFactory(tournament=tournament, first_name="Ada", last_name="Lovelace")
    give_role(ada, judge)
    page = host_page
    dialog = page.locator(".rcj-dialog")  # an error opens the info dialog, never a toast

    def refused(box):
        with page.expect_response(lambda r: "inline" in r.url and r.request.method == "POST") as r:
            box.click()
        assert r.value.status == 400
        expect(box).to_be_checked()
        expect(dialog).to_contain_text("which asks you to confirm")
        expect(dialog).not_to_contain_text("Reload the page")
        _confirm_dialog(page)

    page.goto(_url("people", tournament))
    row = page.get_by_role("row").filter(has_text="Rita Whistle")
    row.get_by_role("button", name="Roles of Rita Whistle").click()
    refused(row.get_by_role("checkbox", name=role.label))
    expect(row.locator("[data-role-summary]")).to_have_text(role.label)

    def saves(act):
        with page.expect_response(lambda r: "inline" in r.url and r.request.method == "POST") as r:
            act()
        assert r.value.ok
        return set(ada.assignments.values_list("role_id", flat=True))

    row = page.get_by_role("row").filter(has_text="Ada Lovelace")
    open_picklist(row, "input[value='rescue']")
    assert saves(row.locator("[data-row-type] input[value='rescue']").check) == {judge.pk}
    reviewer = permission_role(tournament, "rescue.reviewer")
    # From the keyboard: Enter opens the picker, Space ticks.
    row.get_by_role("button", name="Roles of Ada Lovelace").press("Enter")
    boxes = row.locator("[data-role-menu]")
    expect(boxes.locator("input[value='soccer.inspector']")).to_have_count(1)
    expect(boxes.locator("input[value='soccer.inspector']")).to_be_hidden()  # another sport's
    tick = boxes.get_by_role("checkbox", name=reviewer.label)
    assert saves(lambda: tick.press("Space")) == {judge.pk, reviewer.pk}
    names = row.locator("[data-role-summary]").inner_text().split(", ")
    assert set(names) == {judge.label, reviewer.label}

    page.get_by_role("link", name="Grid", exact=True).click()
    refused(page.get_by_label(f"{role.label} for Rita Whistle", exact=True))
    tick = page.get_by_label(f"{inspector.label} for Ada Lovelace", exact=True)
    with page.expect_response(lambda r: "inline" in r.url and r.request.method == "POST") as saved:
        tick.check()
    assert saved.value.ok
    page.reload()
    expect(page.get_by_label(f"{inspector.label} for Ada Lovelace", exact=True)).to_be_checked()


def test_who_sees_the_join_links_follows_the_switch_before_it_is_saved(host_page, smoke):
    """The line after a switch is changed is the script's own text, not the server's."""
    tournament = smoke.tournament
    ensure_default_join_links(tournament)
    page = host_page
    page.goto(_url("join_links", tournament))
    shown = page.locator("[data-join-lines] li").last
    expect(shown).to_have_text(SENTENCES["shown_on_staff"])  # the server's, before any change
    page.get_by_label("Show the join links to members", exact=True).uncheck()
    expect(shown).to_have_text(SENTENCES["shown_off"])
    page.get_by_label("Show the join links to members", exact=True).check()
    expect(shown).to_have_text(SENTENCES["shown_on_staff"])  # the script's, after a change


def test_the_new_wish_pill_sits_inside_its_line_and_clear_of_the_text_below(host_page, smoke):
    """The "New" pill after a wish never overlaps the line under the wishes (it once sat on the
    edge of a box pulled up under the list)."""
    from django.utils import timezone

    first = {"role_name": "Referee", "league": None, "rank": 1}
    second = {"role_name": "Soccer: Document reviewer", "league": None, "rank": 2}
    person = PersonFactory(
        tournament=smoke.tournament,
        status="approved",
        applied_at=timezone.now(),
        decided_at=timezone.now(),
        preferred_roles=[first, second],
        application_decided={"wishes": [first], "note": ""},
        wishes_changed_at=timezone.now(),
    )
    page = host_page
    page.goto(_url("person_edit", smoke.tournament, pk=person.pk))

    pill = page.locator(".person-wishes .pill")
    expect(pill).to_have_count(1)
    expect(page.locator(".person-wishes li").first).to_contain_text("Soccer: Referee")
    for width in (1600, 1000, 390):  # the layout follows a resize: no reload needed
        page.set_viewport_size({"width": width, "height": 900})
        line = pill.locator("xpath=ancestor::li").bounding_box()
        mark = pill.bounding_box()
        below = page.locator("#upd-wishes").bounding_box()
        assert (
            line["y"] <= mark["y"]
            and mark["y"] + mark["height"] <= line["y"] + line["height"] + 0.5
        ), (width, line, mark)
        assert mark["y"] + mark["height"] <= below["y"] + 0.5, (width, mark, below)
