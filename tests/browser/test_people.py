"""People: click-through flows for the volunteer form, Volunteer applications, Everyone, Join
links, Roles and the standalone / slot manager setting; plus the W3-E1 checks."""

import re

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect

from core.models import ApplicationDraft, JoinLink, Role
from core.people.applications import SENTENCES
from core.people.drafts import save_draft
from core.people.join_links import ensure_default_join_links
from core.people.models import Person
from core.people.service import give_role, permission_role, referee_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    make_applicant,
)
from soccer.tests.factories import RefereeFactory
from tests.browser.conftest import open_picklist
from tests.browser.picklist import pick


def _sign_in(context, live_server, user):
    """Swap the browser's session for ``user``'s (no e-mail round trip)."""
    client = Client()
    client.force_login(user)
    context.clear_cookies()
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )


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


def test_apply_with_ranked_roles_and_languages_then_the_approved_role_shows_in_the_sidebar(
    page, context, live_server, smoke
):
    tournament = smoke.tournament
    _open_for_applications(tournament)
    RoleFactory(tournament=tournament, league=None, name="Runner")
    referee = referee_role(tournament)
    applicant = UserFactory()
    home = _url("dashboard", tournament)

    _sign_in(context, live_server, applicant)
    page.goto(home)
    expect(_sidebar(page).get_by_role("link", name="My schedule")).to_have_count(0)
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
    page.get_by_label("I have read this privacy notice", exact=True).check()
    page.get_by_role("button", name="Send request", exact=True).click()
    expect(page.get_by_text("pending", exact=True)).to_be_visible()
    expect(page.get_by_text("Referee, Runner", exact=True)).to_be_visible()

    _sign_in(context, live_server, smoke.host)
    page.goto(_url("applications", tournament))
    row = page.get_by_role("row").filter(has_text="Vera Newcomer")
    expect(row.locator("ol li")).to_have_text(["Soccer: Referee", "Runner"])
    expect(row.get_by_text("English, German", exact=True)).to_be_visible()
    # A Referee wish pre-ticks the referee role; a committee role never is.
    expect(row.get_by_label(referee.label, exact=True)).to_be_checked()
    expect(row.get_by_label("Soccer committee", exact=True)).not_to_be_checked()
    # Only the first wish pre-ticks its role (the design: "pre-filled with the first wish"), so the
    # second, Runner, starts unticked. The roles are ticked in the dialog that Approve opens.
    expect(row.get_by_label("Runner", exact=True)).not_to_be_checked()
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
    given = set(
        Role.objects.filter(assignments__person__user=applicant).values_list("pk", flat=True)
    )
    assert referee.pk in given and Role.objects.filter(pk__in=given, name="Runner").exists()
    page.get_by_role("link", name=re.compile(r"^Accepted \(\d+")).click()
    expect(page.get_by_role("row").filter(has_text="Vera Newcomer")).to_contain_text(
        f"Accepted by {smoke.host.email}"
    )

    _sign_in(context, live_server, applicant)
    page.goto(home)
    expect(_sidebar(page).get_by_role("link", name="My schedule").first).to_be_visible()


def test_a_veto_moves_the_application_to_rejected_and_tells_the_applicant(
    page, context, live_server, smoke
):
    tournament = smoke.tournament
    _open_for_applications(tournament)
    applicant = make_applicant(tournament=tournament, first_name="Dan", last_name="Declined")

    _sign_in(context, live_server, smoke.host)
    page.goto(_url("applications", tournament))
    row = page.get_by_role("row").filter(has_text="Dan Declined")
    row.get_by_role("button", name="Veto", exact=True).click()
    _confirm_dialog(page)
    # The veto leads to the rejection e-mail, and sending it back to the tab.
    expect(page.get_by_role("heading", name="Send the rejection e-mail")).to_be_visible()
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.get_by_text("Nobody is waiting for approval.")).to_be_visible()
    page.get_by_role("link", name=re.compile(r"^Rejected \(\d+")).click()
    expect(page.get_by_role("row").filter(has_text="Dan Declined")).to_contain_text("Rejected by")

    _sign_in(context, live_server, applicant.user)
    page.goto(_url("volunteer_form", tournament))
    expect(page.get_by_text("was not accepted, so you cannot send it again")).to_be_visible()
    expect(page.get_by_role("button", name="Send request", exact=True)).to_have_count(0)


def test_everyone_add_person_give_a_role_in_the_grid_and_switch_layouts_keeping_the_filter(
    host_page, smoke
):
    tournament = smoke.tournament
    tournament.default_roles.clear()  # Add person then pre-ticks no role
    inspector = permission_role(tournament, "soccer.inspector")
    PersonFactory(tournament=tournament, first_name="Bob", last_name="Other")
    page = host_page

    page.goto(_url("people", tournament))
    page.get_by_role("link", name="Add person", exact=True).click()
    page.get_by_label("First name", exact=True).fill("Ada")
    page.get_by_label("Last name", exact=True).fill("Lovelace")
    page.get_by_label(re.compile(r"^E-?mail", re.I)).first.fill("ada@example.org")
    page.locator("main form button[type=submit].btn-primary").last.click()
    expect(page.get_by_role("row").filter(has_text="Ada Lovelace")).to_have_count(1)

    search = page.get_by_label("Name or e-mail", exact=True)
    search.fill("Lovelace")
    search.press("Enter")
    expect(page.get_by_role("row").filter(has_text="Bob Other")).to_have_count(0)

    page.get_by_role("link", name="Grid", exact=True).click()
    tick = page.get_by_label(f"{inspector.label} for Ada Lovelace", exact=True)
    expect(tick).not_to_be_checked()
    expect(page.get_by_label("Name or e-mail", exact=True)).to_have_value("Lovelace")
    expect(page.get_by_role("row").filter(has_text="Bob Other")).to_have_count(0)
    with page.expect_response(lambda r: "inline" in r.url and r.request.method == "POST") as saved:
        tick.check()
    assert saved.value.ok

    page.get_by_role("link", name="Table", exact=True).click()
    expect(page.get_by_label("Name or e-mail", exact=True)).to_have_value("Lovelace")
    row = page.get_by_role("row").filter(has_text="Ada Lovelace")
    expect(row).to_contain_text(inspector.name)
    expect(page.get_by_role("row").filter(has_text="Bob Other")).to_have_count(0)

    page.reload()
    page.get_by_role("link", name="Grid", exact=True).click()
    expect(page.get_by_label(f"{inspector.label} for Ada Lovelace", exact=True)).to_be_checked()


def test_the_live_summary_names_who_sees_the_invite_card_as_the_server_does(host_page, smoke):
    """With volunteers not deciding applications, the sentence after a switch is changed (the
    script's own text, not the server's) says volunteers see no link."""
    tournament = smoke.tournament
    tournament.volunteers_may_decide_requests = False
    tournament.save()
    JoinLink.create_for(tournament, label="Saturday helpers", roles=[referee_role(tournament)])
    page = host_page
    page.goto(_url("join_links", tournament))
    shown = page.locator("[data-join-lines] li").last  # the "who sees the links" line
    expect(shown).to_have_text(SENTENCES["shown_on_staff"])  # the server's, before any change

    page.get_by_label("Show the join links to members", exact=True).uncheck()
    expect(shown).to_have_text(SENTENCES["shown_off"])
    page.get_by_label("Show the join links to members", exact=True).check()
    expect(shown).to_have_text(SENTENCES["shown_on_staff"])  # the script's, after a change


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


@pytest.mark.console_errors_ok("each refused save answers 400, which the browser logs")
def test_a_refused_referee_role_stays_ticked_without_a_reload_line(host_page, smoke):
    """Everyone refuses to take the last referee role (it deletes the referee record; the
    person's page asks first): the row goes back to its saved state, in both layouts."""
    tournament = smoke.tournament
    role = referee_role(tournament)
    referee = RefereeFactory(
        tournament=tournament,
        person__first_name="Rita",
        person__last_name="Whistle",
        person__league_type="soccer",
        person__status=Person.Status.APPROVED,
    )
    give_role(referee.person, role)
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

    page.get_by_role("link", name="Grid", exact=True).click()
    refused(page.get_by_label(f"{role.label} for Rita Whistle", exact=True))


def test_join_link_created_edited_and_auto_approved_gives_its_roles(
    page, context, live_server, smoke
):
    tournament = smoke.tournament
    tournament.default_roles.clear()
    reviewer = permission_role(tournament, "soccer.reviewer")  # join links carry permission roles
    inspector = permission_role(tournament, "soccer.inspector")

    _sign_in(context, live_server, smoke.host)
    page.goto(_url("join_links", tournament))
    page.get_by_role("link", name="Add join link", exact=True).click()
    page.get_by_label("Label", exact=True).fill("Saturday helpers")
    page.get_by_label(inspector.label, exact=True).check()
    page.get_by_label("Auto-approve", exact=True).check()
    page.get_by_role("button", name="Create join link", exact=True).click()
    expect(page.get_by_role("heading", name="Join link: Saturday helpers")).to_be_visible()

    page.get_by_label(reviewer.label, exact=True).check()
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_role("link", name="Back to Join links", exact=True).click()
    row = page.get_by_role("row").filter(has_text="Saturday helpers")
    expect(row).to_contain_text(inspector.label)
    expect(row).to_contain_text(reviewer.label)
    expect(row.get_by_text("on", exact=True)).to_be_visible()  # auto-approve

    link = JoinLink.objects.get(tournament=tournament, label="Saturday helpers")
    joiner = UserFactory()
    _sign_in(context, live_server, joiner)
    page.goto(f"/join/{link.code}/")
    page.get_by_label("First name", exact=True).fill("Jo")
    page.get_by_label("Last name", exact=True).fill("Joiner")
    page.get_by_label("I have read this privacy notice", exact=True).check()
    page.get_by_role("button", name="Join", exact=True).click()
    expect(page.get_by_text(f"You joined {tournament.name} as a volunteer.")).to_be_visible()
    person = Person.objects.get(tournament=tournament, user=joiner)
    assert person.status == Person.Status.APPROVED
    assert set(person.assignments.values_list("role", flat=True)) == {inspector.pk, reviewer.pk}


def test_roles_create_a_custom_role_and_rename_it(host_page, smoke):
    tournament = smoke.tournament
    page = host_page

    page.goto(_url("roles", tournament))
    page.get_by_role("link", name="New custom role", exact=True).click()
    page.get_by_label("Name", exact=True).fill("Runner desk")
    page.locator("main form button[type=submit].btn-primary").last.click()
    custom = page.get_by_role("row").filter(has_text="Runner desk")
    expect(custom).to_have_count(1)

    custom.get_by_role("link", name="Edit", exact=True).click()
    page.get_by_label("Name", exact=True).fill("Gate desk")
    page.locator("main form button[type=submit].btn-primary").last.click()
    expect(page.get_by_role("row").filter(has_text="Gate desk")).to_have_count(1)
    expect(page.get_by_role("row").filter(has_text="Runner desk")).to_have_count(0)
    assert Role.objects.filter(tournament=tournament, name="Gate desk").exists()


def test_slot_manager_setting_hides_applications_and_the_form_shows_the_notice(
    page, context, live_server, smoke
):
    tournament = smoke.tournament
    _open_for_applications(tournament)
    applications = _sidebar(page).get_by_role("link", name="Volunteer applications")

    _sign_in(context, live_server, smoke.host)
    page.goto(_url("dashboard", tournament))
    expect(applications).to_have_count(1)
    page.goto(_url("edit", tournament))
    pick(
        page.locator("fieldset", has=page.locator("legend", has_text="People come from")),
        "Slot manager",
    )
    page.get_by_role("button", name="Save", exact=True).click()
    page.goto(_url("dashboard", tournament))
    # Nothing waits: the organizer's link leads to the Settings tab (past tournaments).
    expect(applications).to_have_attribute("href", _url("applications_settings", tournament))

    _sign_in(context, live_server, UserFactory())
    page.goto(_url("volunteer_form", tournament))
    expect(page.get_by_text("Volunteers apply in the slot manager")).to_be_visible()
    expect(page.get_by_role("button", name="Send request")).to_have_count(0)


@pytest.mark.ledger("VA-02", "WORD-1", "FU2-Q1", "FU2-Q2")
def test_ck_vol_52_approve_on_applications_and_count_drops(host_page, smoke):
    request = make_applicant(
        tournament=smoke.tournament, first_name="Mia", last_name="Applicant", referee=False
    )
    page = host_page
    response = page.goto(_url("join_links", smoke.tournament))
    assert response.status == 200
    expect(page.get_by_label("Show the join links to members", exact=True)).to_be_visible()
    response = page.goto(_url("applications", smoke.tournament))
    assert response.status == 200
    badge = (
        _sidebar(page)
        .get_by_role("link", name="Volunteer applications")
        .locator('[title="Waiting for approval (1)"]')
    )
    expect(badge).to_be_visible()
    row = page.get_by_role("row").filter(has_text="Mia Applicant")
    expect(row).to_have_count(1)
    row.get_by_role("button", name="Approve", exact=True).click()
    page.get_by_role("dialog", name="Accept Mia Applicant").get_by_role(
        "button", name="Accept", exact=True
    ).click()
    expect(page.get_by_text("Nobody is waiting for approval.")).to_be_visible()
    expect(badge).to_have_count(0)
    request.refresh_from_db()
    assert request.status == "approved"


def test_remind_drafts_now_reminds_everyone_with_an_unsent_draft(host_page, smoke):
    tournament = smoke.tournament
    _open_for_applications(tournament)
    for user in (UserFactory(), UserFactory()):
        save_draft(tournament, user, {})
    page = host_page
    page.goto(_url("applications_drafts", tournament))
    page.get_by_role("button", name="Remind drafts now", exact=True).click()
    expect(page.get_by_role("row").filter(has_text=f"by {smoke.host.email}")).to_have_count(2)
    assert not ApplicationDraft.objects.filter(
        tournament=tournament, last_reminded_by__isnull=True
    ).exists()


@pytest.mark.ledger("VA-04")
@pytest.mark.parametrize("sport", ["rescue", "onstage"])
def test_ck_vol_54_non_soccer_link_does_not_make_a_referee(host_page, smoke, sport):
    LeagueFactory(tournament=smoke.tournament, abbrev=sport.upper(), league_type=sport)
    ensure_default_join_links(smoke.tournament)
    label = "Rescue volunteers" if sport == "rescue" else "OnStage volunteers"
    link = JoinLink.objects.get(tournament=smoke.tournament, label=label)
    page = host_page
    page.goto(f"/join/{link.code}/")
    expect(page.get_by_text("Leagues you can referee", exact=True)).to_have_count(0)
    page.get_by_label("First name", exact=True).fill("Nora")
    page.get_by_label("Last name", exact=True).fill("Volunteer")
    page.get_by_label("I have read this privacy notice", exact=True).check()
    page.get_by_role(
        "button", name="Join" if link.approves_at_once else "Send request", exact=True
    ).click()
    if link.approves_at_once:
        expect(page.get_by_text("You joined", exact=False).first).to_be_visible()
    else:
        expect(page.get_by_text("Your request", exact=False).first).to_be_visible()
    assert not smoke.tournament.referees.filter(person__user=smoke.host).exists()
    assert (
        Person.objects.get(user=smoke.host, tournament=smoke.tournament).offers_to_referee is False
    )


@pytest.mark.ledger("VA-03")
def test_ck_vol_53_request_button_hidden_for_permissions(host_page, smoke):
    smoke.tournament.is_public = True
    smoke.tournament.accept_volunteer_requests = True
    smoke.tournament.save()
    host_page.goto(f"/t/{smoke.tournament.slug}/")
    expect(host_page.get_by_role("link", name="Request to volunteer", exact=True)).to_have_count(0)


@pytest.mark.parametrize("width", [1600, 390])
def test_a_held_card_opened_on_the_dashboard_keeps_confirm_now_beside_the_name(
    page, context, live_server, smoke, width
):
    """An approval group member opens "Roles they get" on a held application: the card offers the
    roles the hold started with, ticked, the block picker stays, and "Confirm now" stays in its
    row."""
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
    host.post(_url("application_decide", tournament, pk=person.pk), {"decision": "approve"})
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
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(_url("dashboard", tournament))

    card = page.locator(".dash-request").filter(has_text="Clara Jensen")
    card.get_by_text("Roles they get", exact=True).click()
    roles = card.get_by_role("group", name="Roles they get when approved")
    expect(roles.get_by_role("checkbox", name="Rescue judge", exact=True)).to_be_checked()
    expect(card.locator(".form-label", has_text="Accommodation block")).to_be_visible()
    who = card.locator(".dash-request-who").bounding_box()
    confirm = card.get_by_role("button", name="Confirm now", exact=True).bounding_box()
    panel = card.locator(".dash-request-approve details").bounding_box()
    # Beside the name on a wide screen (wrapped under it on a phone), and above the opened roles.
    if width > 760:
        assert (
            confirm["y"] < who["y"] + who["height"] and who["y"] < confirm["y"] + confirm["height"]
        )
    assert confirm["y"] + confirm["height"] <= panel["y"] + 0.5, (confirm, panel)


@pytest.mark.parametrize("width", [1600, 1000, 390])
def test_the_new_wish_pill_sits_inside_its_line_and_clear_of_the_text_below(
    host_page, smoke, width
):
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
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(_url("person_edit", smoke.tournament, pk=person.pk))

    pill = page.locator(".person-wishes .pill")
    expect(pill).to_have_count(1)
    expect(page.locator(".person-wishes li").first).to_contain_text("Soccer: Referee")
    line = pill.locator("xpath=ancestor::li").bounding_box()
    mark = pill.bounding_box()
    below = page.locator("#upd-wishes").bounding_box()
    assert line["y"] <= mark["y"] and mark["y"] + mark["height"] <= line["y"] + line["height"] + 0.5
    assert mark["y"] + mark["height"] <= below["y"] + 0.5, (mark, below)
