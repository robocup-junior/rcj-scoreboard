"""Role tick lists for added people, and who may approve and grant what (U007, Q11, Q11a)."""

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from core.default_roles import assignable_keys, chosen_roles, role_ticks, roles_for_keys
from core.models import JoinLink
from core.models_people import Role
from core.people import link_people, permission_role
from core.roles import ROLES
from core.tests.factories import TournamentFactory, UserFactory, make_applicant
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission, held_keys, permission_assignments

pytestmark = pytest.mark.django_db

# Committee roles and the referee role are never a default (Ruling AN).
DEFAULTS = {key for key, role in ROLES.items() if role.may_be_default}


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _grant(tournament, user, *roles):
    for role in roles:
        give_permission(user, tournament, role)
    return user


def _decide(client, req, **extra):
    return client.post(_url("application_decide", req.tournament, pk=req.pk), extra)


def _approve(client, req, roles=None):
    """Approve ``req`` with the roles of the permission keys ``roles`` ticked (an unknown key is
    posted as is, as a crafted post would)."""
    data = {"decision": "approve"}
    if roles is not None:
        ids = [permission_role(req.tournament, k).pk if k in ROLES else k for k in roles]
        data |= {"roles_shown": "1", "roles": ids}
    return _decide(client, req, **data)


def _picked_keys(picks) -> dict:
    """``{permission key: pick}`` of an application's role picks (keyed by role id)."""
    roles = Role.objects.in_bulk([int(pick.key) for pick in picks])
    return {roles[int(pick.key)].permission: pick for pick in picks}


# -- the tick list ---------------------------------------------------------------


def test_default_ticks_are_every_default_role_for_a_host(tournament, host):
    ticks = role_ticks(tournament, host)
    assert [t.key for t in ticks] == list(ROLES)  # one source: the default-roles module
    assert {t.key for t in ticks if t.checked} == DEFAULTS
    assert not any(t.disabled for t in ticks)  # a host may still tick the others
    assert "host" not in {t.key for t in ticks}


def test_default_ticks_follow_the_tournaments_default_roles(tournament, host):
    tournament.default_roles.remove(*roles_for_keys(tournament, ["soccer.committee"]))
    ticks = {t.key: t for t in role_ticks(tournament, host)}
    assert not ticks["soccer.committee"].checked
    assert not ticks["soccer.committee"].disabled  # a host may still tick it
    assert ticks["soccer.inspector"].checked
    assert not ticks["soccer.scorekeeper"].checked  # the referee role is never a default


def test_a_non_host_may_only_offer_what_they_hold(tournament):
    user = _grant(tournament, UserFactory(), "soccer.inspector")
    assert assignable_keys(user, tournament) == {"soccer.inspector"}
    ticks = {t.key: t for t in role_ticks(tournament, user)}
    assert ticks["soccer.inspector"].checked
    assert ticks["soccer.reviewer"].disabled and ticks["soccer.reviewer"].reason
    assert not ticks["soccer.reviewer"].checked
    assert [
        role.permission
        for role in chosen_roles(["soccer.inspector", "soccer.reviewer", "host"], tournament, user)
    ] == ["soccer.inspector"]


def test_a_committee_keeps_its_own_sports_non_committee_roles(tournament):
    chair = _grant(tournament, UserFactory(), "soccer.committee")
    keys = assignable_keys(chair, tournament)
    assert "soccer.scorekeeper" in keys and "soccer.committee" not in keys
    assert not any(k.startswith("rescue.") for k in keys)


# -- volunteer-request approval ----------------------------------------------------


@pytest.fixture
def pending(tournament):
    return make_applicant(tournament=tournament)


def test_approval_pre_ticks_the_defaults_on_the_page(host_client, tournament, pending):
    page = host_client.get(_url("applications", tournament))
    picks = _picked_keys(page.context["people"][0].role_picks)
    # The applicant offers to referee, so the referee role is pre-ticked too (Ruling AO).
    expected = DEFAULTS | {"soccer.scorekeeper"}
    assert {key for key, pick in picks.items() if key and pick.checked} == expected
    html = page.content.decode()
    assert 'name="roles"' in html and 'name="roles_shown"' in html


def test_host_approval_grants_exactly_the_ticked_roles(host_client, tournament, pending):
    _approve(host_client, pending, ["soccer.scorekeeper", "soccer.inspector"])
    assert held_keys(tournament, pending.user) == {"soccer.scorekeeper", "soccer.inspector"}
    entries = LogEntry.objects.get_for_objects(permission_assignments(tournament, pending.user))
    assert entries.count() == 2
    assert {e.additional_data["reason"] for e in entries} == {"volunteer application approved"}
    assert {e.actor_id for e in entries} == {
        pending.tournament.memberships.get(role="host").user_id
    } or all(e.actor_id for e in entries)


def test_host_approval_with_nothing_ticked_grants_nothing(host_client, tournament, pending):
    _approve(host_client, pending, [])
    assert held_keys(tournament, pending.user) == set()
    assert tournament.people.filter(user=pending.user).exists()


def test_host_cannot_grant_host_by_post(host_client, tournament, pending):
    _approve(host_client, pending, ["host", "tournament.host"])
    assert held_keys(tournament, pending.user) == set()
    assert not tournament.memberships.filter(user=pending.user).exists()


def test_approval_without_a_tick_list_grants_the_defaults(host_client, tournament, pending):
    _approve(host_client, pending)
    assert held_keys(tournament, pending.user) == DEFAULTS | {"soccer.scorekeeper"}


def test_committee_scope_counts_the_leagues_a_requester_can_referee(tournament):
    from core.tests.factories import LeagueFactory

    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    # A committee member is an approved person too: switch off "volunteers may decide" so only
    # the committee's own scope counts.
    tournament.volunteers_may_decide_requests = False
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    rescue_chair = _grant(tournament, UserFactory(), "rescue.committee")
    soccer_chair = _grant(tournament, UserFactory(), "soccer.committee")
    # Ticked only "can referee": still a refereeing wish for the league.
    req = make_applicant(tournament=tournament, leagues=[soccer])
    assert _approve(_client(rescue_chair), req).status_code == 403
    assert _approve(_client(soccer_chair), req).status_code == 302


def test_the_dashboard_request_row_shows_the_leagues_they_can_referee(tournament):
    from core.tests.factories import LeagueFactory

    league = LeagueFactory(tournament=tournament, abbrev="ZQ")
    make_applicant(tournament=tournament, leagues=[league])
    page = _client(_referee_user(tournament)).get(_url("dashboard", tournament)).content.decode()
    assert ">ZQ</code>" in page


def test_a_non_host_approver_cannot_grant_a_role_they_lack(tournament, pending):
    approver = _grant(tournament, UserFactory(), "soccer.scorekeeper")
    # Crafted: roles the approver does not hold, plus host.
    response = _approve(
        _client(approver),
        pending,
        ["soccer.scorekeeper", "soccer.inspector", "soccer.committee", "host"],
    )
    assert response.status_code == 302
    assert held_keys(tournament, pending.user) == {"soccer.scorekeeper"}


def test_a_non_host_approver_without_a_tick_list_gets_only_their_own_roles(tournament, pending):
    approver = _grant(tournament, UserFactory(), "soccer.scorekeeper")
    _approve(_client(approver), pending)
    assert held_keys(tournament, pending.user) == {"soccer.scorekeeper"}


def test_the_dashboard_offers_only_the_roles_they_hold(tournament, pending):
    approver = _grant(tournament, UserFactory(), "soccer.scorekeeper")
    page = _client(approver).get(_url("dashboard", tournament))
    picks = _picked_keys(page.context["decidable_requests"][0].role_picks)
    assert picks.keys() == {"soccer.scorekeeper"}
    assert picks["soccer.scorekeeper"].checked


# -- referees decide as soccer volunteers (Ruling AW) ----------------------------------


def _referee_user(tournament):
    """A referee holding the referee role (Soccer: Referee), so a soccer volunteer."""
    user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=user)
    return _grant(tournament, user, "soccer.scorekeeper")


def test_a_referee_decides_soccer_applications_and_passes_on_their_role(tournament, pending):
    response = _approve(_client(_referee_user(tournament)), pending)
    assert response.status_code == 302
    pending.refresh_from_db()
    assert pending.status == "approved"
    assert held_keys(tournament, pending.user) == {"soccer.scorekeeper"}


def test_a_referee_without_the_referee_role_decides_nothing(tournament, pending):
    user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=user)
    assert _approve(_client(user), pending).status_code == 403
    pending.refresh_from_db()
    assert pending.status == "applied"


def test_a_referee_of_another_tournament_cannot_approve(tournament, pending):
    assert _approve(_client(_referee_user(TournamentFactory())), pending).status_code == 403


def test_a_referee_sees_the_request_on_the_dashboard_only_while_volunteers_decide(
    tournament, pending
):
    client = _client(_referee_user(tournament))
    assert len(client.get(_url("dashboard", tournament)).context["decidable_requests"]) == 1
    tournament.volunteers_may_decide_requests = False
    tournament.save()
    assert client.get(_url("dashboard", tournament)).context["decidable_requests"] == []


def test_self_approval_is_still_refused(tournament):
    own = make_applicant(tournament=tournament)
    RefereeFactory(tournament=tournament, person=own)
    assert _approve(_client(own.user), own).status_code == 403
    own.refresh_from_db()
    assert own.status == "applied"


def test_there_is_no_referee_switch(host_client, tournament):
    page = host_client.get(_url("applications_settings", tournament)).content.decode()
    assert 'name="volunteers_may_decide_requests"' in page
    assert "only for applications of their own sport" in page.casefold()
    assert "referees_may_decide_requests" not in page


# -- referee form: login email ---------------------------------------------------------


def _referee_post(client, tournament, **extra):
    data = {"first_name": "Ada", "last_name": "Lovelace", "active": "on", **extra}
    return client.post(_url("referee_create", tournament), data)


def test_referee_form_shows_the_default_ticks(host_client, tournament):
    page = host_client.get(_url("referee_create", tournament))
    assert {t.key for t in page.context["form"].role_ticks if t.checked} == DEFAULTS
    assert 'name="grant_roles"' in page.content.decode()


def test_referee_form_existing_account_gets_exactly_the_ticked_roles(host_client, tournament):
    user = UserFactory(email="ada@example.test")
    _referee_post(
        host_client,
        tournament,
        email="ada@example.test",
        grant_roles_shown="1",
        grant_roles=["soccer.scorekeeper"],
    )
    assert held_keys(tournament, user) == {"soccer.scorekeeper"}


def _person_keys(tournament, first_name="Ada"):
    person = tournament.referees.get(person__first_name=first_name).person
    return set(
        person.assignments.exclude(role__permission="").values_list("role__permission", flat=True)
    )


def test_referee_form_ticks_wait_on_the_person_for_the_first_login(host_client, tournament):
    _referee_post(
        host_client,
        tournament,
        email="ada@example.test",
        grant_roles_shown="1",
        grant_roles=["soccer.inspector"],
    )
    # The referee role comes with the referee: no tick needed.
    keys = {"soccer.inspector", "soccer.scorekeeper"}
    assert _person_keys(tournament) == keys
    user = UserFactory(email="ada@example.test")
    assert len(link_people(user)) == 1
    assert held_keys(tournament, user) == keys


def test_referee_form_crafted_roles_are_clamped_for_a_committee(tournament):
    chair = _grant(tournament, UserFactory(), "soccer.committee")
    user = UserFactory(email="ada@example.test")
    _referee_post(
        _client(chair),
        tournament,
        email="ada@example.test",
        grant_roles_shown="1",
        grant_roles=["soccer.scorekeeper", "rescue.judge", "soccer.committee", "host"],
    )
    assert held_keys(tournament, user) == {"soccer.scorekeeper"}


def test_referee_form_without_ticks_gives_the_clamped_default_for_a_committee(tournament):
    chair = _grant(tournament, UserFactory(), "soccer.committee")
    _referee_post(_client(chair), tournament, email="ada@example.test")
    keys = _person_keys(tournament)
    assert keys and "soccer.committee" not in keys
    assert "rescue.judge" not in keys
    user = UserFactory(email="ada@example.test")
    assert len(link_people(user)) == 1
    assert "soccer.committee" not in held_keys(tournament, user)
    assert "rescue.committee" not in held_keys(tournament, user)


def test_a_committee_cannot_move_a_hosts_roles_to_another_account(tournament):
    """The roles hang on the person and the account follows the e-mail: a committee member
    changing the e-mail of someone holding a host's roles would hand them to any account."""
    from core.people import give_role, permission_role

    chair = _grant(tournament, UserFactory(), "soccer.committee")
    referee = RefereeFactory(tournament=tournament, person__email="old@example.test")
    give_role(referee.person, permission_role(tournament, "rescue.committee"))
    data = {
        "first_name": referee.person.first_name,
        "last_name": referee.person.last_name,
        "active": "on",
        "email": "new@example.test",
    }
    response = _client(chair).post(_url("referee_edit", tournament, pk=referee.pk), data)
    assert response.status_code == 400
    assert "only an organizer can change" in response.content.decode()
    referee.person.refresh_from_db()
    assert referee.person.email == "old@example.test"


def test_a_committee_cannot_clear_the_email_of_someone_holding_a_hosts_roles(tournament):
    """Clearing the e-mail unlinks the account, so it takes the same gate as changing it."""
    from core.people import give_role, permission_role

    chair = _grant(tournament, UserFactory(), "soccer.committee")
    account = UserFactory(email="old@example.test")
    referee = RefereeFactory(
        tournament=tournament, person__email="old@example.test", person__user=account
    )
    give_role(referee.person, permission_role(tournament, "rescue.committee"))
    data = {
        "first_name": referee.person.first_name,
        "last_name": referee.person.last_name,
        "active": "on",
        "email": "",
        "confirm_reviews": "on",
    }
    response = _client(chair).post(_url("referee_edit", tournament, pk=referee.pk), data)
    assert response.status_code == 400
    assert "only an organizer can change" in response.content.decode()
    referee.person.refresh_from_db()
    assert referee.person.user == account


def test_referee_form_without_ticks_keeps_non_committee_defaults(host_client, tournament):
    user = UserFactory(email="ada@example.test")
    _referee_post(host_client, tournament, email="ada@example.test")
    assert held_keys(tournament, user) == DEFAULTS | {"soccer.scorekeeper"}


# -- referee CSV import ------------------------------------------------------------------


def _csv_upload(client, tournament, *rows):
    body = "first_name,last_name,login_email\n" + "".join(f"{r}\n" for r in rows)
    return client.post(
        _url("referee_import", tournament), {"file": SimpleUploadedFile("r.csv", body.encode())}
    )


def _csv_confirm(client, tournament, **data):
    stash = client.session.get(f"referee_import:{tournament.pk}") or {}
    data.setdefault("preview_id", stash.get("preview_id", ""))
    return client.post(_url("referee_import_confirm", tournament), data, follow=True)


def test_import_preview_shows_the_default_ticks(host_client, tournament):
    response = _csv_upload(host_client, tournament, "Ada,Lovelace,ada@example.test")
    assert {t.key for t in response.context["role_ticks"] if t.checked} == DEFAULTS
    assert 'name="grant_roles"' in response.content.decode()


def test_import_with_a_custom_role_selection(host_client, tournament):
    existing = UserFactory(email="ada@example.test")
    _csv_upload(
        host_client,
        tournament,
        "Ada,Lovelace,ada@example.test",
        "Grace,Hopper,grace@example.test",
    )
    _csv_confirm(
        host_client,
        tournament,
        grant_roles_shown="1",
        grant_roles=["soccer.scorekeeper", "soccer.inspector"],
    )
    assert held_keys(tournament, existing) == {"soccer.scorekeeper", "soccer.inspector"}
    grace = UserFactory(email="grace@example.test")
    link_people(grace)
    assert held_keys(tournament, grace) == {"soccer.scorekeeper", "soccer.inspector"}


def test_import_without_ticks_keeps_the_default(host_client, tournament):
    existing = UserFactory(email="ada@example.test")
    _csv_upload(host_client, tournament, "Ada,Lovelace,ada@example.test")
    _csv_confirm(host_client, tournament)
    # The referee role comes with the referee.
    assert held_keys(tournament, existing) == DEFAULTS | {"soccer.scorekeeper"}


def test_import_clamps_a_crafted_selection(tournament):
    chair = _grant(tournament, UserFactory(), "soccer.committee")
    client = _client(chair)
    existing = UserFactory(email="ada@example.test")
    _csv_upload(client, tournament, "Ada,Lovelace,ada@example.test")
    _csv_confirm(
        client,
        tournament,
        grant_roles_shown="1",
        grant_roles=["soccer.scorekeeper", "rescue.judge", "host"],
    )
    assert held_keys(tournament, existing) == {"soccer.scorekeeper"}


def test_a_join_link_without_roles_grants_no_roles(tournament):
    user = UserFactory()
    code = JoinLink.create_for(tournament, auto_approve=True).code
    _client(user).post(reverse("core:join_code", args=[code]))
    assert held_keys(tournament, user) == set()


def test_rescue_join_request_is_decidable_by_rescue_committee_only(client, tournament):
    from core.join_links import discipline_roles
    from core.tests.factories import LeagueFactory

    LeagueFactory(tournament=tournament, league_type="rescue")
    link = JoinLink.create_for(
        tournament, label="Rescue volunteers", roles=discipline_roles(tournament, "rescue")
    )
    joiner = UserFactory()
    client.force_login(joiner)
    response = client.post(
        reverse("core:join_code", args=[link.code]),
        {"first_name": "Ava", "last_name": "Helper"},
    )
    assert response.status_code == 302
    request = tournament.people.get(user=joiner)
    assert request.preferred_roles == []
    tournament.volunteers_may_decide_requests = False  # only committee scope, as above
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    soccer_chair = _grant(tournament, UserFactory(), "soccer.committee")
    rescue_chair = _grant(tournament, UserFactory(), "rescue.committee")
    assert _approve(_client(soccer_chair), request).status_code == 403
    request.refresh_from_db()
    assert request.status == "applied"
    assert _approve(_client(rescue_chair), request).status_code == 302
    request.refresh_from_db()
    assert request.status == "approved"
