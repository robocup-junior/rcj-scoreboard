"""Hardcoded staff roles: capability checks and who may grant what.

The pages that give and take roles are tested in core/tests/test_people_views.py (Everyone).
"""

import pytest
from django.urls import reverse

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
from tests.facets import facet, run_facets
from tests.helpers import give_permission, make_scorer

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
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")

    assert ROLES["rescue.judge"].caps == frozenset()
    for cap in Cap:
        assert not can(judge, tournament, cap, league=rl)
        assert not can(judge, tournament, cap)
    assert set(leagues_for(judge, tournament, Cap.RESULTS_ENTER)) == set()


def facet_grant_covers_the_whole_sport_including_later_leagues(tournament, rl, so):
    keeper = UserFactory()
    give_permission(keeper, tournament, "soccer.committee")
    later = LeagueFactory(tournament=tournament, abbrev="SX", league_type=League.Type.SOCCER)

    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=so)
    assert can(keeper, tournament, Cap.RESULTS_ENTER, league=later)
    assert not can(keeper, tournament, Cap.RESULTS_ENTER, league=rl)
    assert Cap.RESULTS_ENTER not in staff_snapshot(keeper, tournament).caps(sport="rescue")
    assert set(leagues_for(keeper, tournament, Cap.RESULTS_ENTER)) == {so, later}
    # Two grants do not mix: a Rescue judge who is also Soccer committee.
    assert not can(make_scorer(tournament), tournament, Cap.RESULTS_ENTER, league=rl)


def facet_committee_grants_own_sport_but_never_committee(tournament):
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")

    assert grantable_keys(chair, tournament) == {
        "rescue.inspector",
        "rescue.interviewer",
        "rescue.judge",
        "rescue.reviewer",
    }


def facet_judge_cannot_grant(tournament):
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    assert grantable_keys(judge, tournament) == set()


# -- Below the committee: the Dashboard and your own entries, the leagues on the dashboard --


def _dashboard_url(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def _page_and_aside(client, tournament):
    html = client.get(_dashboard_url(tournament)).content.decode()
    start = html.index('<aside class="sidebar"')
    end = html.index("</aside>", start)
    return html[:start] + html[end:], html[start:end]


def facet_role_holder_reaches_the_leagues_from_the_dashboard_not_the_sidebar(
    client, tournament, rl, so
):
    for role in ["rescue.judge", "soccer.inspector"]:  # the reviewer: the facet below
        with facet((role,)):
            StageFactory(league=rl, league_app="rescue", stage_type="line")
            holder = give_permission(UserFactory(), tournament, role).person.user
            client.force_login(holder)
            slug = tournament.slug

            main, aside = _page_and_aside(client, tournament)

            assert _dashboard_url(tournament) in aside
            for name in (
                "tournament:league_list",
                "tournament:team_list_all",
                "tournament:locations",
            ):
                assert reverse(name, kwargs={"slug": slug}) not in aside, name
            for league in (rl, so):
                league_page = reverse(
                    "tournament:league_detail", kwargs={"slug": slug, "abbrev": league.abbrev}
                )
                assert league_page not in aside
                assert league_page in main


def facet_reviewer_sidebar_has_my_reviews_and_the_league_on_the_dashboard(client, tournament, rl):
    from documents.models import Reviewer

    reviewer = UserFactory()
    Reviewer.objects.create(user=reviewer, league=rl)
    client.force_login(reviewer)

    main, aside = _page_and_aside(client, tournament)

    assert reverse("documents:my_reviews", kwargs={"slug": tournament.slug}) in aside
    league_page = reverse(
        "tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": rl.abbrev}
    )
    assert league_page not in aside
    assert league_page in main


def facet_committee_without_any_league_still_opens_everyone(client, tournament):
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    client.force_login(chair)

    assert Cap.STAFF_GRANT in client.get(_dashboard_url(tournament)).context["nav_caps"]
    assert (
        client.get(reverse("tournament:people", kwargs={"slug": tournament.slug})).status_code
        == 200
    )


def facet_judge_sees_the_public_rescue_pages_on_the_landing(client, tournament, rl):
    StageFactory(league=rl, league_app="rescue", stage_type="line")
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    client.force_login(judge)
    slug = tournament.slug

    landing = client.get(reverse("rescue:landing", kwargs={"slug": slug}))

    league_page = reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": rl.abbrev})
    landing_html = landing.content.decode()
    assert league_page in landing_html
    assert "No Rescue leagues yet" not in landing_html


def test_staff_roles_grant_and_reach_what_they_should(tournament, rl, so, client):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_judge_holds_no_capability_anywhere,
        facet_grant_covers_the_whole_sport_including_later_leagues,
        facet_role_holder_reaches_the_leagues_from_the_dashboard_not_the_sidebar,
        facet_reviewer_sidebar_has_my_reviews_and_the_league_on_the_dashboard,
        facet_judge_sees_the_public_rescue_pages_on_the_landing,
    )


def test_staff_roles_in_a_tournament_without_leagues(tournament, client):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_no_role_holds_a_tournament_capability,
        facet_committee_grants_own_sport_but_never_committee,
        facet_judge_cannot_grant,
        facet_committee_without_any_league_still_opens_everyone,
    )
