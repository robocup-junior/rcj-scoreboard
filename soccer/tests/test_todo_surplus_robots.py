"""The dashboard to-do for robots above a league's robots per team."""

import pytest
from django.urls import reverse

from core.models import TodoDismissal
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo, visible_items
from core.tests.factories import LeagueFactory, TeamFactory
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.tests.calendar_moves_helpers import Group, run_variants

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)
RPT = 2
TITLE_MANY = "{n} robots are above the robots per team. Remove them…"
TITLE_ONE = "1 robot is above the robots per team. Remove it…"
HINT = (
    "Robots per team is 2; some teams still have robots 3 or more. "
    "Open the list to remove them, or dismiss this if they are meant to be there."
)


@pytest.fixture
def soccer(public_tournament):
    league = LeagueFactory(
        tournament=public_tournament, abbrev="SO", name="Soccer", league_type="soccer"
    )
    LeagueInspectionFactory(league=league, robots_per_team=RPT, mode=None)
    return league


def team(soccer):
    team = TeamFactory(league=soccer)
    for number in range(1, RPT + 1):
        RobotFactory(team=team, number=number)
    return team


def _surplus(league, staff=HOST):
    ctx = TodoContext.load(league.tournament, staff=staff, leagues=[league])
    return [i for i in league_todo(league, ctx=ctx) if i.key.startswith(_prefix(league))]


def _prefix(league):
    return f"league:{league.pk}:surplus_robots"


def _post(client, name, tournament, key):
    return client.post(
        reverse(f"tournament:{name}", kwargs={"slug": tournament.slug}), {"key": key}
    )


def _present_only_with_surplus_robots(soccer, team):
    assert _surplus(soccer) == []
    RobotFactory(team=team, number=RPT + 1)
    (item,) = _surplus(soccer)
    assert item.key.startswith(f"{_prefix(soccer)}:")
    assert item.required is False and item.done is False
    assert item.state == "open"


def _a_league_without_inspection_setup_has_no_item(public_tournament):
    league = LeagueFactory(tournament=public_tournament, abbrev="NS", league_type="soccer")
    RobotFactory(team=TeamFactory(league=league), number=5)
    assert _surplus(league) == []


def _title_hint_and_url_for_several_robots(soccer, team):
    RobotFactory(team=team, number=3)
    RobotFactory(team=TeamFactory(league=soccer), number=4)
    (item,) = _surplus(soccer)
    assert item.key.startswith(f"{_prefix(soccer)}:")
    assert item.title == TITLE_MANY.format(n=2)
    assert item.hint == HINT
    assert item.url == reverse(
        "soccer:inspection_surplus_robots",
        kwargs={"slug": soccer.tournament.slug, "abbrev": soccer.abbrev},
    )


def _title_for_one_robot(soccer, team):
    RobotFactory(team=team, number=3)
    (item,) = _surplus(soccer)
    assert item.title == TITLE_ONE
    assert item.hint == HINT


def _dismissing_hides_it_and_is_logged(host_client, soccer, team):
    from auditlog.models import LogEntry

    RobotFactory(team=team, number=3)
    (item,) = _surplus(soccer)
    response = _post(host_client, "todo_dismiss", soccer.tournament, item.key)
    assert response.status_code == 302
    assert TodoDismissal.objects.get().key == item.key
    assert LogEntry.objects.filter(object_repr__contains=item.key).exists()
    (after,) = _surplus(soccer)
    assert after.state == "dismissed"


def _it_comes_back_when_the_number_changes(host_client, soccer, team):
    RobotFactory(team=team, number=3)
    (item,) = _surplus(soccer)
    _post(host_client, "todo_dismiss", soccer.tournament, item.key)
    extra = RobotFactory(team=team, number=4)
    (more,) = _surplus(soccer)
    assert more.key != item.key and more.state == "open"
    extra.delete()
    (same,) = _surplus(soccer)
    assert same.key == item.key and same.state == "dismissed"
    RobotFactory(team=team, number=4)
    _post(host_client, "todo_dismiss", soccer.tournament, _surplus(soccer)[0].key)
    team.robots.filter(number=4).delete()
    (fewer,) = _surplus(soccer)
    assert fewer.key == item.key and fewer.state == "dismissed"
    team.robots.filter(number=3).delete()
    assert _surplus(soccer) == []


def _it_goes_when_the_surplus_is_removed_or_the_number_raised(soccer, team):
    surplus = RobotFactory(team=team, number=3)
    assert len(_surplus(soccer)) == 1
    surplus.delete()
    assert _surplus(soccer) == []
    RobotFactory(team=team, number=3)
    profile = soccer.inspection_setup
    profile.robots_per_team = 3
    profile.save()
    assert _surplus(soccer) == []


def _a_host_and_a_soccer_committee_see_and_dismiss_it(client_for, soccer, team, role):
    RobotFactory(team=team, number=3)
    client = client_for(role)
    staff = HOST if role == "host" else StaffSnapshot(grants=frozenset({"soccer.committee"}))
    (item,) = _surplus(soccer, staff)
    assert item.actionable_by(staff)
    assert item in visible_items([item], staff)
    assert _post(client, "todo_dismiss", soccer.tournament, item.key).status_code == 302
    assert TodoDismissal.objects.get().key == item.key


def _others_cannot_act_on_it(client_for, soccer, team, role):
    RobotFactory(team=team, number=3)
    (item,) = _surplus(soccer)
    staff = StaffSnapshot(grants=frozenset({role}))
    assert not item.actionable_by(staff)
    assert item not in visible_items([item], staff)
    response = _post(client_for(role), "todo_dismiss", soccer.tournament, item.key)
    assert response.status_code == 403
    assert not TodoDismissal.objects.exists()


def _other_robots_with_the_same_count_bring_it_back(host_client, soccer, team):
    first = RobotFactory(team=team, number=3)
    (item,) = _surplus(soccer)
    _post(host_client, "todo_dismiss", soccer.tournament, item.key)
    first.delete()
    assert _surplus(soccer) == []
    RobotFactory(team=TeamFactory(league=soccer), number=3)
    (back,) = _surplus(soccer)
    assert back.title == TITLE_ONE
    assert back.key != item.key and back.state == "open"


def _the_dashboard_shows_the_item_with_its_link(host_client, soccer, team):
    RobotFactory(team=team, number=3)
    RobotFactory(team=team, number=4)
    page = host_client.get(reverse("tournament:dashboard", kwargs={"slug": soccer.tournament.slug}))
    html = page.content.decode()
    url = reverse(
        "soccer:inspection_surplus_robots",
        kwargs={"slug": soccer.tournament.slug, "abbrev": soccer.abbrev},
    )
    assert TITLE_MANY.format(n=2) in html
    assert f'href="{url}"' in html


def _the_query_count_does_not_grow_with_the_inspected_leagues(public_tournament):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.setup.todo import tournament_todo
    from core.tests.factories import TournamentFactory

    def inspected(tournament, n):
        league = LeagueFactory(tournament=tournament, abbrev=f"S{n}", league_type="soccer")
        LeagueInspectionFactory(league=league, robots_per_team=RPT, mode=None)
        RobotFactory(team=TeamFactory(league=league), number=RPT + 1)

    small, big = TournamentFactory(), TournamentFactory()
    for n in range(2):
        inspected(small, n)
    for n in range(5):
        inspected(big, n)
    counts = []
    for tournament in (small, big):
        with CaptureQueriesContext(connection) as ctx:
            grouped = tournament_todo(TodoContext.load(tournament, staff=HOST))
        counts.append(len(ctx))
        keys = [i.key for items in grouped.values() for i in items]
        assert sum(":surplus_robots:" in key for key in keys) == tournament.leagues.count()
    assert counts[0] == counts[1], counts


def test_todo_surplus_robots(soccer, public_tournament, host_client, client_for, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _a_league_without_inspection_setup_has_no_item,
            _the_query_count_does_not_grow_with_the_inspected_leagues,
            Group(
                "team",
                [
                    _present_only_with_surplus_robots,
                    _title_hint_and_url_for_several_robots,
                    _title_for_one_robot,
                    _dismissing_hides_it_and_is_logged,
                    _it_comes_back_when_the_number_changes,
                    _it_goes_when_the_surplus_is_removed_or_the_number_raised,
                    (_a_host_and_a_soccer_committee_see_and_dismiss_it, {"role": "host"}),
                    (
                        _a_host_and_a_soccer_committee_see_and_dismiss_it,
                        {"role": "soccer.committee"},
                    ),
                    (_others_cannot_act_on_it, {"role": "soccer.inspector"}),
                    (_others_cannot_act_on_it, {"role": "rescue.committee"}),
                    _other_robots_with_the_same_count_bring_it_back,
                    _the_dashboard_shows_the_item_with_its_link,
                ],
            ),
        ],
        soccer=soccer,
        public_tournament=public_tournament,
        host_client=host_client,
        host=host,
        client_for=client_for,
        lazy={"team": team},
    )
