"""Hardcoded staff roles: capability checks and who may grant what.

The pages that give and take roles are tested in core/tests/test_people_views.py (Everyone).
"""

import pytest
from django.urls import reverse

from core.models import League, TournamentMembership
from core.people.service import grantable_keys, take_role
from core.roles import ROLES, TOURNAMENT_CAPS, Cap
from core.scopes import can, leagues_for
from core.tests.facet_runner import rolled_back, run_facets
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from tests.helpers import give_permission, held_keys, make_scorer

pytestmark = pytest.mark.django_db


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
    assert not can(keeper, tournament, Cap.RESULTS_ENTER, sport="rescue")
    assert set(leagues_for(keeper, tournament, Cap.RESULTS_ENTER)) == {so, later}


def facet_former_editor_scores_soccer_but_not_rescue(tournament, rl, so):
    """Migration core/0026 turned every EDITOR into a Rescue judge plus a Scorekeeper (now the results desk: judge + soccer committee)."""
    scorer = make_scorer(tournament)
    assert can(scorer, tournament, Cap.RESULTS_ENTER, league=so)
    assert not can(scorer, tournament, Cap.RESULTS_ENTER, league=rl)


def facet_host_grants_every_role_including_committee(tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    assert grantable_keys(host, tournament) == set(ROLES)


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


def _provision(tournament, abbrev, subleague):
    from rescue.league_provisioning import provision_rescue_league

    league = LeagueFactory(tournament=tournament, abbrev=abbrev, league_type=League.Type.RESCUE)
    provision_rescue_league(league, subleague)
    return league


def facet_rescue_wide_reviewer_covers_every_rescue_league_until_revoked(tournament):
    from documents.models import Reviewer

    line = _provision(tournament, "RL", "line")
    reviewer = UserFactory(email="rev@example.org")
    grant = give_permission(reviewer, tournament, "rescue.reviewer")
    maze = _provision(tournament, "RM", "maze")  # created after the grant

    rows = Reviewer.objects.filter(user=reviewer)
    assert set(rows.values_list("league", flat=True)) == {line.pk, maze.pk}

    take_role(grant.person, grant.role)
    assert not rows.exists()


def facet_one_account_holds_several_roles(client, tournament, rl):
    from documents.models import Reviewer

    person = UserFactory(email="judge.reviewer@example.org")
    give_permission(person, tournament, "rescue.judge")
    give_permission(person, tournament, "rescue.reviewer")

    assert held_keys(tournament, person) == {"rescue.judge", "rescue.reviewer"}
    assert Reviewer.objects.filter(user=person, league=rl).exists()
    assert can(person, tournament, Cap.DOCS_REVIEW, league=rl)

    client.force_login(person)
    page = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert "My reviews" in page.content.decode()


def facet_linked_referee_reaches_my_matches_on_a_private_tournament(client, tournament, rl):
    from soccer.tests.factories import RefereeFactory

    user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=user)
    client.force_login(user)
    slug = tournament.slug

    assert client.get(reverse("tournament:my_matches", kwargs={"slug": slug})).status_code == 200
    # Seeing the tournament grants no internal data.
    assert client.get(reverse("tournament:people", kwargs={"slug": slug})).status_code == 403
    assert client.get(reverse("tournament:locations", kwargs={"slug": slug})).status_code == 403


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
    for role in ["rescue.judge", "rescue.reviewer", "soccer.inspector"]:
        with rolled_back((role,)):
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


def facet_committee_sidebar_adds_enter_results_to_the_visitors_navigation(
    client, tournament, rl, so
):
    keeper = give_permission(UserFactory(), tournament, "soccer.committee").person.user
    client.force_login(keeper)

    _, aside = _page_and_aside(client, tournament)

    assert reverse("soccer:results_entry", kwargs={"slug": tournament.slug}) in aside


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


def facet_judge_sees_the_public_rescue_pages_on_dashboard_and_landing(client, tournament, rl):
    StageFactory(league=rl, league_app="rescue", stage_type="line")
    judge = UserFactory()
    give_permission(judge, tournament, "rescue.judge")
    client.force_login(judge)
    slug = tournament.slug

    dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": slug}))
    landing = client.get(reverse("rescue:landing", kwargs={"slug": slug}))

    assert dashboard.status_code == landing.status_code == 200
    league_page = reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": rl.abbrev})
    assert league_page in dashboard.content.decode()
    landing_html = landing.content.decode()
    assert league_page in landing_html
    assert "No Rescue leagues yet" not in landing_html
    # Setup pages stay hidden: the judge holds no capability to open them.
    for name in ("tournament:locations", "cabinet:browse"):
        assert reverse(name, kwargs={"slug": slug}) not in landing_html, name


def test_staff_roles_grant_and_reach_what_they_should(tournament, rl, so, client):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_judge_holds_no_capability_anywhere,
        facet_grant_covers_the_whole_sport_including_later_leagues,
        facet_former_editor_scores_soccer_but_not_rescue,
        facet_one_account_holds_several_roles,
        facet_linked_referee_reaches_my_matches_on_a_private_tournament,
        facet_role_holder_reaches_the_leagues_from_the_dashboard_not_the_sidebar,
        facet_committee_sidebar_adds_enter_results_to_the_visitors_navigation,
        facet_reviewer_sidebar_has_my_reviews_and_the_league_on_the_dashboard,
        facet_judge_sees_the_public_rescue_pages_on_dashboard_and_landing,
    )


def test_staff_roles_in_a_tournament_without_leagues(tournament, client):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_no_role_holds_a_tournament_capability,
        facet_host_grants_every_role_including_committee,
        facet_committee_grants_own_sport_but_never_committee,
        facet_judge_cannot_grant,
        facet_rescue_wide_reviewer_covers_every_rescue_league_until_revoked,
        facet_committee_without_any_league_still_opens_everyone,
    )
