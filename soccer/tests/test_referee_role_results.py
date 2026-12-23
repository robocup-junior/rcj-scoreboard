"""A referee holds no results-entry permission set: they edit the result of their own assigned
matches and nothing else. Results for every match and the teams' contact details (Discord, phone)
are the Soccer committee's (Ruling AZ)."""

import pytest
from django.urls import reverse
from django.utils.timezone import now

from core.models import TeamContact
from core.people.service import assign_role, referee_role
from core.roles import Cap
from core.scopes import staff_snapshot
from core.tests.factories import PersonFactory, UserFactory, make_applicant
from soccer.models import Match
from soccer.permissions import can_edit_match
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
from soccer.tests.scheduling_helpers import scheduled_match
from tests.facets import facet
from tests.helpers import decide_data, make_caller

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

PHONE = "+436601234567"


@pytest.fixture
def own(stage):
    match = scheduled_match(stage)
    TeamContact.objects.create(
        team=match.home_team, email="m@example.test", phone=PHONE, consent_at=now()
    )
    return match


@pytest.fixture
def other(stage):
    return scheduled_match(stage)


@pytest.fixture
def referee_user(tournament, own):
    """A referee holding the referee role, assigned to ``own`` only."""
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    assign_role(referee.person, referee_role(tournament), by=make_caller("host", tournament))
    MatchRefereeFactory(match=own, referee=referee)
    return user


def _edit(match):
    return reverse(
        "soccer:match_edit",
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
    )


def _post(client, match, home_goals):
    return client.post(
        _edit(match),
        {
            "version": match.version,
            "status": "completed",
            "home_goals": home_goals,
            "away_goals": "0",
            "forfeit_side": "",
            "comment": "",
        },
    )


def facet_a_referee_holds_no_capability_through_the_role(tournament, referee_user):
    snapshot = staff_snapshot(referee_user, tournament)
    assert not snapshot.has_role
    assert not snapshot.caps() & {Cap.RESULTS_ENTER, Cap.TEAMS_REACH_VIEW, Cap.SCHEDULE_VIEW}


def facet_a_referee_edits_the_result_of_their_own_match(client, referee_user, own):
    client.force_login(referee_user)
    assert _post(client, own, "3").status_code == 302
    own.refresh_from_db()
    assert (own.status, own.home_goals) == (Match.Status.COMPLETED, 3)


def facet_a_referee_cannot_edit_another_match(client, referee_user, other):
    client.force_login(referee_user)
    assert client.get(_edit(other)).status_code == 403
    assert _post(client, other, "3").status_code == 403
    other.refresh_from_db()
    assert other.status != Match.Status.COMPLETED and other.home_goals is None


def facet_a_referee_has_no_results_desk(client, tournament, referee_user):
    client.force_login(referee_user)
    desk = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    assert client.get(desk).status_code == 403


def facet_a_referee_does_not_see_how_to_reach_a_team(client, referee_user, own):
    client.force_login(referee_user)
    body = client.get(_edit(own)).content.decode()
    assert "Reach team" not in body and PHONE not in body


def facet_the_soccer_committee_enters_any_result_and_sees_team_contacts(client, tournament, other):
    client.force_login(make_caller("soccer.committee", tournament))
    assert _post(client, other, "2").status_code == 302
    other.refresh_from_db()
    assert (other.status, other.home_goals) == (Match.Status.COMPLETED, 2)
    TeamContact.objects.create(
        team=other.home_team, email="o@example.test", phone="+436609999999", consent_at=now()
    )
    body = client.get(_edit(other)).content.decode()
    assert "Reach team" in body and "+436609999999" in body


def facet_approving_a_referee_wish_gives_no_results_for_all(host_client, tournament, other):
    person = make_applicant(tournament=tournament, referee=True)
    response = host_client.post(
        reverse("tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}),
        decide_data(person, "approve", roles=[referee_role(tournament).pk], roles_shown="1"),
    )
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.referee.active
    snapshot = staff_snapshot(person.user, tournament)
    assert not snapshot.caps() & {Cap.RESULTS_ENTER, Cap.TEAMS_REACH_VIEW}
    assert not can_edit_match(person.user, other)


def facet_the_referee_role_needs_no_email_address(tournament):
    host = make_caller("host", tournament)
    person = PersonFactory(tournament=tournament, email="")
    assert assign_role(person, referee_role(tournament), by=host) is True
    assert person.referee.active and person.user_id is None


def facet_a_referee_wish_preticks_the_referee_role_which_gives_nothing_more(
    host_client, tournament
):
    make_applicant(tournament=tournament, referee=True)
    page = host_client.get(reverse("tournament:applications", kwargs={"slug": tournament.slug}))
    [row] = page.context["people"]
    ticked = {tick.label for tick in row.role_picks if tick.checked}
    assert referee_role(tournament).label in ticked  # the wish pre-ticks it (Ruling AO)
    assert not any("committee" in label.lower() for label in ticked)


@pytest.mark.django_db
def test_scenarios(request, tournament):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, tournament) as get:  # a_referee_holds_no_capability_through_the_role
        facet_a_referee_holds_no_capability_through_the_role(
            tournament=tournament, referee_user=get("referee_user")
        )
    with facet(request, tournament) as get:  # a_referee_edits_the_result_of_their_own_match
        facet_a_referee_edits_the_result_of_their_own_match(
            client=get("client"), referee_user=get("referee_user"), own=get("own")
        )
    with facet(request, tournament) as get:  # a_referee_cannot_edit_another_match
        facet_a_referee_cannot_edit_another_match(
            client=get("client"), referee_user=get("referee_user"), other=get("other")
        )
    with facet(request, tournament) as get:  # a_referee_has_no_results_desk
        facet_a_referee_has_no_results_desk(
            client=get("client"), tournament=tournament, referee_user=get("referee_user")
        )
    with facet(request, tournament) as get:  # a_referee_does_not_see_how_to_reach_a_team
        facet_a_referee_does_not_see_how_to_reach_a_team(
            client=get("client"), referee_user=get("referee_user"), own=get("own")
        )
    with facet(
        request, tournament
    ) as get:  # the_soccer_committee_enters_any_result_and_sees_team_contacts
        facet_the_soccer_committee_enters_any_result_and_sees_team_contacts(
            client=get("client"), tournament=tournament, other=get("other")
        )
    with facet(request, tournament) as get:  # approving_a_referee_wish_gives_no_results_for_all
        facet_approving_a_referee_wish_gives_no_results_for_all(
            host_client=get("host_client"), tournament=tournament, other=get("other")
        )
    with facet(request, tournament) as get:  # the_referee_role_needs_no_email_address
        facet_the_referee_role_needs_no_email_address(tournament=tournament)
    with facet(
        request, tournament
    ) as get:  # a_referee_wish_preticks_the_referee_role_which_gives_nothing_more
        facet_a_referee_wish_preticks_the_referee_role_which_gives_nothing_more(
            host_client=get("host_client"), tournament=tournament
        )
