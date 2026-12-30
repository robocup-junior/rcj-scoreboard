"""The Join links list and edit page, Ruling AT (auto-approve gives the referee role only when
ticked) and the standalone / slot manager setting."""

import re

import pytest
from django.urls import reverse

from core.models import JoinLink, Tournament
from core.people.applications import wishes_changed
from core.people.models import Person, Role
from core.people.service import referee_role
from core.tests.factories import LeagueFactory, UserFactory, make_applicant
from core.tests.volunteer_form_helpers import TICK
from core.views.join import link_role_groups, link_role_labels
from soccer.models import Referee
from tests.helpers import decide_data, link_keys, roles

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _slot_manager(tournament):
    tournament.people_source = Tournament.PeopleSource.SLOT_MANAGER
    tournament.save(update_fields=["people_source"])


def test_the_list_and_edit_pages_and_their_actions(
    host_client, client_for, tournament, monkeypatch
):
    """One link through the Join links list, its edit page and the actions of the edit form."""
    JoinLink.create_for(tournament, label="Inspectors", roles=roles(tournament, "soccer.inspector"))
    off = JoinLink.create_for(tournament, label="Old helpers", active=False)
    html = host_client.get(_url("join_links", tournament)).content.decode()
    assert "Add join link" in html
    assert _url("join_link_new", tournament) in html
    for link in tournament.join_links.all():
        assert _url("join_link_edit", tournament, pk=link.pk) in html
    assert "Soccer: Robot inspector" in html
    assert "join-qr-mini" in html
    # Each row has Edit and Delete buttons; the label itself is no link.
    assert html.count(">Edit</a>") == html.count(">Delete</button>") == 2
    # The old inline editor and its text links are gone.
    assert "Edit label, roles and approval" not in html
    assert off.label in html

    # Create opens the new link's page.
    response = host_client.post(
        _url("join_link_create", tournament),
        {
            "action": "create",
            "then": "edit",
            "label": "Saturday",
            "roles_shown": "1",
            "roles": ["soccer.inspector"],
            "auto_approve": "on",
            "active_shown": "1",
            "active": "on",
        },
    )
    saturday = tournament.join_links.get(label="Saturday")
    assert response.url == _url("join_link_edit", tournament, pk=saturday.pk)
    assert saturday.auto_approve and saturday.active
    assert link_keys(saturday) == ["soccer.inspector"]

    # The edit page: QR code and link to copy, a grid of preset roles by sport without committee
    # roles, the referee as a role of its own.
    link = JoinLink.create_for(tournament, label="Helpers")
    edit = _url("join_link_edit", tournament, pk=link.pk)
    action = _url("join_link_action", tournament, pk=link.pk)
    page = host_client.get(edit)
    html = page.content.decode()
    assert "join-link-large" in html and "join-qr-svg" in html
    assert link.code in html and "data-copy-target" in html
    for word in ("Back to Join links", "Save", "Cancel", "New code"):
        assert f">{word}</" in html, word
    assert ">Turn off</" not in html and ">Delete</" not in html  # Turn off is the Active box
    assert 'name="active"' in html and "info-tip" in html
    assert "link-role-grid" in html and 'scope="colgroup"' in html
    assert 'value="soccer.committee"' not in html and 'value="rescue.committee"' not in html
    assert re.search(r'name="roles" value="referee"', html)
    assert not re.search(r'value="referee"[^>]*checked', html)

    # Changing only the roles blocks an old save.
    token = page.context["link_form"]["token"].value()
    link.roles.set(roles(tournament, "soccer.inspector"))
    response = host_client.post(
        action, {"action": "save", "label": "Draft", "roles_shown": "1", "token": token}
    )
    assert response.status_code == 409
    assert response.context["form"]["label"].value() == "Draft"
    assert response.context["latest_url"] == edit
    link.refresh_from_db()
    assert link.label == "Helpers"
    assert link_keys(link) == ["soccer.inspector"]

    # A committee role in the post is dropped. The referee tick is stored on the link, and an
    # unticked save removes it.
    form = {"action": "save", "label": "Helpers", "roles_shown": "1"}
    host_client.post(action, {**form, "roles": ["soccer.committee", "soccer.inspector"]})
    assert link_keys(link) == ["soccer.inspector"]
    host_client.post(action, {**form, "roles": ["referee", "soccer.inspector"]})
    link = tournament.join_links.get(pk=link.pk)
    assert link.gives_referee
    assert referee_role(tournament) in link.roles.all()
    assert link_keys(link) == ["soccer.inspector", ""]
    html = host_client.get(edit).content.decode()
    assert re.search(r'value="referee"[^>]*checked', html)
    host_client.post(action, {**form, "roles": ["soccer.inspector"]})
    link = tournament.join_links.get(pk=link.pk)
    assert not link.gives_referee
    assert link_keys(link) == ["soccer.inspector"]

    # A forged referee tick is ignored when the poster may not give it. Someone who cannot edit
    # links at all changes nothing.
    forged = {**form, "roles": ["referee"]}
    assert client_for("soccer.committee").post(action, forged).status_code == 403
    assert not tournament.join_links.get(pk=link.pk).gives_referee
    monkeypatch.setattr(
        "core.views.join.assignable_roles", lambda user, tournament: Role.objects.none()
    )
    host_client.post(action, forged)
    assert not tournament.join_links.get(pk=link.pk).gives_referee
    monkeypatch.undo()

    # Save turns a link off (Active unticked) and New code replaces the code.
    host_client.post(action, {"action": "save", "label": "Helpers", "active_shown": "1"})
    link.refresh_from_db()
    assert not link.active
    old = link.code
    host_client.post(action, {"action": "recreate"})
    link.refresh_from_db()
    assert link.active and link.code != old

    # Delete removes the link and goes back to ``next``.
    back = _url("dashboard", tournament)
    response = host_client.post(action, {"action": "delete", "next": back})
    assert response.url == back
    assert not tournament.join_links.filter(pk=link.pk).exists()


def test_a_default_link_stays_gone_once_deleted(host_client, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    LeagueFactory(tournament=tournament, league_type="soccer")
    host_client.get(_url("join_links", tournament))
    default = tournament.join_links.get(label="Soccer volunteers")
    response = host_client.post(
        _url("join_link_action", tournament, pk=default.pk), {"action": "delete"}
    )
    assert response.url == _url("join_links", tournament)
    host_client.get(_url("join_links", tournament))
    assert not tournament.join_links.exists()


def test_the_link_role_labels(host, tournament):
    # A link that approves at once names no committee role.
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    link = JoinLink.create_for(
        tournament,
        auto_approve=True,
        roles=roles(tournament, "soccer.committee", "soccer.inspector"),
    )
    labels = link_role_labels(link)
    assert len(labels) == 1 and "ommittee" not in labels[0]
    # The Soccer columns of the link form drop the sport prefix.
    soccer = dict(link_role_groups(tournament, host))["Soccer"]
    labels = [label for label, _tick in soccer]
    assert labels[-1] == "Referee"
    assert not any(label.startswith("Soccer") for label in labels)


def test_auto_approve_makes_a_referee_only_when_the_referee_role_is_ticked(client, tournament):
    """Ruling AT: an auto-approve link makes a referee only when Soccer: Referee is ticked."""

    def join(link, **extra):
        user = UserFactory(first_name="Grace", last_name="Hopper")
        client.force_login(user)
        response = client.post(
            reverse("core:join_code", args=[link.code]),
            {"first_name": "Grace", "last_name": "Hopper", **TICK, **extra},
        )
        return response, tournament.people.get(user=user)

    league = LeagueFactory(tournament=tournament, league_type="soccer")
    link = JoinLink.create_for(tournament, auto_approve=True, roles=[referee_role(tournament)])
    _response, person = join(link, leagues=[league.pk])
    assert person.status == Person.Status.APPROVED
    assert Referee.objects.filter(person=person, active=True).exists()
    assert person.assignments.filter(role__is_referee=True).exists()
    assert person.wishes_changed_at is None
    assert person.group_league == league  # the only league of their role
    # Without it they are approved and the offer waits.
    link = JoinLink.create_for(
        tournament, auto_approve=True, roles=roles(tournament, "soccer.inspector")
    )
    _response, person = join(link, leagues=[league.pk])
    assert person.status == Person.Status.APPROVED
    assert not Referee.objects.filter(person=person, active=True).exists()
    assert not person.assignments.filter(role__is_referee=True).exists()
    assert person.assignments.filter(role__permission="soccer.inspector").exists()
    assert person.offers_to_referee
    # The "wishes changed" marker: the offer waits on the Approved tab.
    assert wishes_changed(person)
    # Without it and without leagues nothing waits: the leagues are optional here.
    response, person = join(link)
    assert response.status_code == 302
    assert person.status == Person.Status.APPROVED
    assert person.wishes_changed_at is None


def test_the_general_switches_save_only_themselves(host_client, public_tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    tournament = public_tournament
    tournament.show_join_link_to_members = True
    tournament.save(update_fields=["show_join_link_to_members"])
    page = host_client.get(_url("join_links", tournament))
    html = page.content.decode()
    assert 'name="accept_volunteer_requests"' in html
    assert "Show the referee join link to members" not in html
    assert _url("volunteer_form", tournament) in html
    assert "data-slot-manager" not in html
    panel = page.context["join_panel"]
    # Someone else turned the other switch meanwhile: only the edited switch is guarded.
    tournament.show_join_link_to_members = False
    tournament.save(update_fields=["show_join_link_to_members"])
    url = _url("join_link_settings", tournament)
    data = {
        "fields": "accept_volunteer_requests",
        "token": panel["application_switch"]["token"].value(),
    }
    assert host_client.post(url, data).status_code == 302
    tournament.refresh_from_db()
    assert not tournament.accept_volunteer_requests
    assert not tournament.show_join_link_to_members  # not overwritten with the page's value
    data = {
        "fields": "show_join_link_to_members",
        "token": panel["visibility_switch"]["token"].value(),
    }
    assert host_client.post(url, data).status_code == 409


def test_the_slot_manager_setting_hides_applications_but_waiting_ones_stay_decidable(
    host_client, client, public_tournament
):
    """Ruling AV: applications sent before the switch to the slot manager stay decidable."""
    tournament = public_tournament
    applications = _url("applications", tournament)
    dashboard = _url("dashboard", tournament)
    settings_url = _url("applications_settings", tournament)
    assert f'href="{applications}"' in host_client.get(dashboard).content.decode()
    html = host_client.get(_url("applications_settings", tournament)).content.decode()
    assert re.search(rf'active"\s+href="{applications}"', html)
    assert not re.search(rf'active"\s+href="{_url("roles", tournament)}"', html)
    html = host_client.get(_url("edit", tournament)).content.decode()
    assert 'name="people_source"' in html and 'name="slot_manager_season"' in html

    applicant = make_applicant(tournament=tournament, referee=False, last_name="Byron")
    listed = make_applicant(
        tournament=tournament, referee=False, status=Person.Status.WAITLISTED, last_name="Clark"
    )
    _slot_manager(tournament)
    assert f'href="{applications}"' in host_client.get(dashboard).content.decode()
    page = host_client.get(applications)
    assert b"Volunteers apply in the" not in page.content and b"Byron" in page.content
    host_client.post(
        _url("application_decide", tournament, pk=applicant.pk), decide_data(applicant, "approve")
    )
    applicant.refresh_from_db()
    assert applicant.status == Person.Status.APPROVED
    # The waiting list keeps the pages open too.
    assert f'href="{applications}"' in host_client.get(dashboard).content.decode()
    # So does a veto of the last one: it can be lifted there.
    for decision, status in (
        ("decline", Person.Status.DECLINED),
        ("lift", Person.Status.APPLIED),
        ("approve", Person.Status.APPROVED),
    ):
        host_client.post(
            _url("application_decide", tournament, pk=listed.pk), decide_data(listed, decision)
        )
        listed.refresh_from_db()
        assert listed.status == status
        if decision == "decline":
            declined = _url("applications_declined", tournament)
            assert b"Clark" in host_client.get(declined).content
    aside = host_client.get(dashboard).content.decode()
    assert f'href="{applications}"' not in aside
    assert f'href="{settings_url}"' in aside
    for name in ("applications", "applications_approved"):
        response = host_client.get(_url(name, tournament))
        assert response.status_code == 200
        assert b"Volunteers apply in the" in response.content
    html = host_client.get(_url("applications_settings", tournament)).content.decode()
    assert re.search(rf'active"\s+href="{settings_url}"', html)
    # The volunteer form points to the slot manager.
    client.force_login(UserFactory())
    response = client.get(_url("volunteer_form", tournament))
    assert response.status_code == 200
    assert b"Volunteers apply in the" in response.content
    assert b'name="first_name"' not in response.content
    assert not tournament.accepts_volunteer_requests
