"""Hardcoded staff roles: capability checks and who may grant what.

The pages that give and take roles are tested in core/tests/test_people_views.py (Everyone).
"""

import pytest

from core.models import League
from core.people.service import grantable_keys
from core.roles import ROLES, TOURNAMENT_CAPS, Cap
from core.scopes import can, leagues_for, staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from tests.facets import scenario
from tests.helpers import give_permission, make_caller, make_scorer, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def facet_no_role_holds_a_tournament_capability():
    """Organizer-only gates (the Volunteer applications Settings tab, Join links) rest on this."""
    assert TOURNAMENT_CAPS
    for role in ROLES.values():
        assert not role.caps & TOURNAMENT_CAPS, role.key


@pytest.fixture
def tournament():
    return TournamentFactory(is_public=False)


@pytest.fixture
def rl(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)


@pytest.fixture
def so(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", league_type=League.Type.SOCCER)


def facet_judge_holds_no_capability_anywhere(tournament, rl, so):
    judge = make_caller("rescue.judge", tournament)

    assert ROLES["rescue.judge"].caps == frozenset()
    for cap in Cap:
        assert not can(judge, tournament, cap, league=rl)
        assert not can(judge, tournament, cap)
    assert set(leagues_for(judge, tournament, Cap.RESULTS_ENTER)) == set()


def facet_grant_covers_the_whole_sport_including_later_leagues(tournament, rl, so):
    keeper = make_caller("soccer.committee", tournament)
    later = LeagueFactory(tournament=tournament, abbrev="SX", league_type=League.Type.SOCCER)

    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=so)
    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=later)
    assert not can(keeper, tournament, Cap.RESULTS_ENTER, league=rl)
    assert Cap.RESULTS_ENTER not in staff_snapshot(keeper, tournament).caps(sport="rescue")
    assert set(leagues_for(keeper, tournament, Cap.RESULTS_ENTER)) == {so, later}
    # Two grants do not mix: a Rescue judge who is also Soccer committee.
    assert not can(make_scorer(tournament), tournament, Cap.RESULTS_ENTER, league=rl)


def facet_committee_grants_own_sport_but_never_committee(tournament):
    chair = make_caller("rescue.committee", tournament)

    assert grantable_keys(chair, tournament) == {
        "rescue.inspector",
        "rescue.interviewer",
        "rescue.judge",
        "rescue.reviewer",
    }


def facet_judge_cannot_grant(tournament):
    judge = make_caller("rescue.judge", tournament)
    assert grantable_keys(judge, tournament) == set()


# -- Below the committee: the Dashboard and your own entries, the leagues on the dashboard --


def _page_and_aside(client, tournament):
    html = client.get(url("dashboard", tournament)).content.decode()
    start = html.index('<aside class="sidebar"')
    end = html.index("</aside>", start)
    return html[:start] + html[end:], html[start:end]


# The reviewer: the facet below.
@pytest.mark.parametrize("role", ["rescue.judge", "soccer.inspector"])
def facet_role_holder_reaches_the_leagues_from_the_dashboard_not_the_sidebar(
    client, tournament, rl, so, role
):
    StageFactory(league=rl, league_app="rescue", stage_type="line")
    holder = give_permission(UserFactory(), tournament, role).person.user
    client.force_login(holder)

    main, aside = _page_and_aside(client, tournament)

    assert url("dashboard", tournament) in aside
    for name in (
        "tournament:league_list",
        "tournament:team_list_all",
        "tournament:locations",
    ):
        assert url(name, tournament) not in aside, name
    for league in (rl, so):
        league_page = url("league_detail", league)
        assert league_page not in aside
        assert league_page in main


def facet_reviewer_sidebar_has_my_reviews_and_the_league_on_the_dashboard(client, tournament, rl):
    from documents.models import Reviewer

    reviewer = UserFactory()
    Reviewer.objects.create(user=reviewer, league=rl)
    client.force_login(reviewer)

    main, aside = _page_and_aside(client, tournament)

    assert url("documents:my_reviews", tournament) in aside
    league_page = url("league_detail", rl)
    assert league_page not in aside
    assert league_page in main


def facet_committee_without_any_league_still_opens_everyone(client, tournament):
    client.force_login(make_caller("rescue.committee", tournament))

    assert Cap.STAFF_GRANT in client.get(url("dashboard", tournament)).context["nav_caps"]
    assert client.get(url("people", tournament)).status_code == 200


def facet_judge_sees_the_public_rescue_pages_on_the_landing(client, tournament, rl):
    StageFactory(league=rl, league_app="rescue", stage_type="line")
    client.force_login(make_caller("rescue.judge", tournament))

    landing = client.get(url("rescue:landing", tournament))

    league_page = url("league_detail", rl)
    landing_html = landing.content.decode()
    assert league_page in landing_html
    assert "No Rescue leagues yet" not in landing_html


test_staff_roles_grant_and_reach_what_they_should = scenario("rl", "so", "client")


test_staff_roles_in_a_tournament_without_leagues = scenario(
    "tournament",
    "client",
    facets=[
        facet_no_role_holds_a_tournament_capability,
        facet_committee_grants_own_sport_but_never_committee,
        facet_judge_cannot_grant,
        facet_committee_without_any_league_still_opens_everyone,
    ],
)
