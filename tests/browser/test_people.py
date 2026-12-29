"""People: click-through flows for the volunteer form, Volunteer applications, Everyone, Join
links, Roles and the standalone / slot manager setting; plus the W3-E1 checks."""

import pytest
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.models import JoinLink, Role
from core.people.join_links import ensure_default_join_links
from core.people.join_summary import SENTENCES
from core.people.models import Person
from core.people.service import give_role, permission_role, referee_role
from core.tests.factories import (
    PersonFactory,
    RoleFactory,
    UserFactory,
    make_applicant,
)
from soccer.tests.factories import RefereeFactory
from tests.browser.conftest import open_picklist, sign_in
from tests.helpers import decide_data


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
def test_ck_vol_52_apply_ranked_then_approve_drops_the_count_and_gives_the_roles(
    page, context, live_server, smoke
):
    """The JS of the flow: ranking wishes, the closed pick lists of the referee card and of the
    accept dialog. What the server decides (pre-ticked roles, tabs, sidebar) is in
    core/tests/test_applications.py::test_approve_assigns_picked_roles_in_one_step and
    core/tests/test_volunteer_accounts_e1.py."""
    tournament = smoke.tournament
    _open_for_applications(tournament)
    RoleFactory(tournament=tournament, league=None, name="Runner")
    referee = referee_role(tournament)
    applicant = UserFactory()

    _sign_in(context, live_server, applicant)
    page.goto(_url("volunteer_form", tournament))
    page.get_by_label("First name", exact=True).fill("Vera")
    page.get_by_label("Last name", exact=True).fill("Newcomer")
    page.get_by_role("button", name="Add Runner", exact=True).click()
    page.get_by_role("button", name="Add Soccer: Referee", exact=True).click()
    page.get_by_role("button", name="Move Soccer: Referee up", exact=True).click()
    # The referee card asks for a league (a closed pick list).
    open_picklist(page, 'input[name="leagues"]')
    page.locator('input[name="leagues"]').check()
    page.keyboard.press("Escape")
    open_picklist(page, page.get_by_label("English", exact=True))
    page.get_by_label("English", exact=True).check()
    page.get_by_label("German", exact=True).check()
    page.keyboard.press("Escape")  # close the list: it covers the Send button
    page.get_by_label("I have read and accept the privacy notice", exact=True).check()
    page.get_by_role("button", name="Send request", exact=True).click()
    expect(page.locator("[data-waiting]")).to_be_visible()

    _sign_in(context, live_server, smoke.host)
    page.goto(_url("applications", tournament))
    badge = (
        _sidebar(page)
        .get_by_role("link", name="Volunteer applications")
        .locator('[title="Waiting for approval (1)"]')
    )
    expect(badge).to_be_visible()
    row = page.get_by_role("row").filter(has_text="Vera Newcomer")
    expect(row.locator("ol li")).to_have_text(["Soccer: Referee", "Runner"])  # the ranking sent
    row.get_by_role("button", name="Approve", exact=True).click()
    dialog = page.get_by_role("dialog", name="Accept Vera Newcomer")
    open_picklist(dialog, 'input[name="roles"]')
    dialog.get_by_label("Runner", exact=True).check()
    # Escape closes the pick list, not the dialog, and keeps the tick.
    page.keyboard.press("Escape")
    expect(dialog.locator("[data-pl-pop-panel]")).to_be_hidden()
    expect(dialog.get_by_label("Runner", exact=True)).to_be_checked()
    dialog.get_by_role("button", name="Accept", exact=True).click()
    expect(page.get_by_text("Nobody is waiting for approval.")).to_be_visible()
    expect(badge).to_have_count(0)
    given = set(
        Role.objects.filter(assignments__person__user=applicant).values_list("pk", flat=True)
    )
    assert referee.pk in given and Role.objects.filter(pk__in=given, name="Runner").exists()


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


def test_the_live_warning_distinguishes_limited_and_hidden_join_links(host_page, smoke):
    """Show who can share a multi-sport link in the saved and live warning."""
    tournament = smoke.tournament
    tournament.accept_volunteer_requests = False
    tournament.volunteers_may_decide_requests = True
    tournament.save()
    ensure_default_join_links(tournament)
    for link in tournament.join_links.all():  # only the link below is live
        link.deactivate()
    JoinLink.create_for(
        tournament,
        label="Both sports",
        auto_approve=True,
        roles=[
            permission_role(tournament, "soccer.inspector"),
            permission_role(tournament, "rescue.judge"),
        ],
    )
    page = host_page
    page.goto(_url("join_links", tournament))
    warning = page.locator("[data-join-warning]")
    expect(warning).to_be_visible()
    warning_text = warning.locator("[data-join-warning-text]")
    expect(warning_text).to_contain_text(
        "these links (Both sports) only if they belong to every sport"
    )
    expect(warning.get_by_role("button", name="Mark as done")).to_be_visible()
    limited = warning_text.inner_text()

    show = page.get_by_label("Show the join links to members", exact=True)
    show.uncheck()
    expect(warning_text).to_contain_text("Both sports) but is not shown to members")
    show.check()
    expect(warning_text).to_have_text(limited)

    # Stage 2 (the live summary): with volunteers not deciding applications, the line "who sees
    # the links" after a switch is changed is the script's own text, not the server's.
    tournament.volunteers_may_decide_requests = False
    tournament.save()
    page.reload()
    shown = page.locator("[data-join-lines] li").last
    expect(shown).to_have_text(SENTENCES["shown_on_staff"])  # the server's, before any change
    page.get_by_label("Show the join links to members", exact=True).uncheck()
    expect(shown).to_have_text(SENTENCES["shown_off"])
    page.get_by_label("Show the join links to members", exact=True).check()
    expect(shown).to_have_text(SENTENCES["shown_on_staff"])  # the script's, after a change


def test_confirm_now_on_a_held_card_sits_beside_the_name_and_opens_the_hold_s_roles(
    page, context, live_server, smoke
):
    """On the dashboard, an approval group member's "Confirm now" on a held application sits
    beside the name on a wide screen, and its dialog offers the roles the hold started with,
    ticked, and the block picker."""
    from core.people.accommodation_models import AccommodationBlock
    from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode

    tournament = smoke.tournament
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.accommodation_enabled = True
    tournament.save(update_fields=["approval_mode", "accommodation_enabled"])
    AccommodationBlock.objects.create(
        tournament=tournament, name="Everyone else", beds=3, is_default=True
    )
    person = make_applicant(
        tournament=tournament, first_name="Clara", last_name="Jensen", referee=False
    )
    host = Client()
    host.force_login(smoke.host)
    host.post(_url("application_decide", tournament, pk=person.pk), decide_data(person, "hold"))
    person.refresh_from_db()
    assert person.status == Person.Status.HELD
    approver = UserFactory()
    group = ApprovalGroup.objects.create(
        tournament=tournament,
        name="RCJ International",
        kind=ApprovalGroup.Kind.APPROVERS,
        side="international",
    )
    ApprovalGroupMember.objects.create(group=group, user=approver)
    # The tournament is private: the approver reaches it as one of its people.
    PersonFactory(tournament=tournament, status=Person.Status.APPROVED, user=approver)
    _sign_in(context, live_server, approver)
    page.set_viewport_size({"width": 1600, "height": 900})
    page.goto(_url("dashboard", tournament))

    card = page.locator(".dash-request").filter(has_text="Clara Jensen")
    confirm = card.get_by_role("button", name="Confirm now", exact=True)
    who = card.locator(".dash-request-who").bounding_box()
    box = confirm.bounding_box()
    assert box["y"] < who["y"] + who["height"] and who["y"] < box["y"] + box["height"]
    confirm.click()
    dialog = page.get_by_role("dialog", name="Accept Clara Jensen")
    open_picklist(dialog, 'input[name="roles"]')
    expect(dialog.get_by_label("Rescue judge", exact=True)).to_be_checked()
    page.keyboard.press("Escape")
    expect(dialog.locator(".form-label", has_text="Accommodation block")).to_be_visible()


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
