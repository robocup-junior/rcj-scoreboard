"""Filter bar and saved per-user filters on the Referees and Teams lists (#263)."""

import datetime
import zoneinfo

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import UserPreference
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from inspection.models import LeagueInspection
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament(db):
    """Public, so the anonymous case can filter the public schedule."""
    return TournamentFactory(is_public=True)


@pytest.fixture
def client_as(client_for, tournament):
    """``client_for`` plus ``"inspector"``: a soccer Robot inspector grant."""

    def make(role):
        if role != "inspector":
            return client_for(role)
        user = UserFactory()
        give_permission(user, tournament, "soccer.inspector")
        new_client = Client()
        new_client.force_login(user)
        return new_client

    return make


def referees_url(tournament):
    return reverse("tournament:referee_list", kwargs={"slug": tournament.slug})


def teams_url(tournament):
    return reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})


def referee_names(response):
    return [r.person.first_name for r in response.context["referees"]]


def team_names(response):
    return [t.name for _, teams, _caps in response.context["teams_by_league"] for t in teams]


@pytest.fixture
def referees(tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="VS", name="Vision")
    ann = RefereeFactory(
        tournament=tournament, person__first_name="Ann", person__last_name="Archer"
    )
    bob = RefereeFactory(
        tournament=tournament, person__first_name="Bob", person__last_name="Banner", active=False
    )
    cid = RefereeFactory(
        tournament=tournament, person__first_name="Cid", person__last_name="Carter"
    )
    RefereeLeagueEligibilityFactory(referee=ann, league=league)
    RefereeLeagueEligibilityFactory(referee=bob, league=league)
    RefereeLeagueEligibilityFactory(referee=cid, league=other)
    return {"ann": ann, "bob": bob, "cid": cid, "other": other}


def test_referee_filters_narrow_the_list(client_for, tournament, league, referees):
    client = client_for("host")
    url = referees_url(tournament)

    assert referee_names(client.get(url)) == ["Ann", "Bob", "Cid"]
    assert client.get(url).context["count_label"] == "3 referees"
    assert referee_names(client.get(url, {"league": league.pk})) == ["Ann", "Bob"]
    # Substring of the first or the last name, case-insensitive.
    assert referee_names(client.get(url, {"q": "AN"})) == ["Ann", "Bob"]
    assert referee_names(client.get(url, {"q": "carter"})) == ["Cid"]
    assert referee_names(client.get(url, {"status": "active"})) == ["Ann", "Cid"]
    assert referee_names(client.get(url, {"status": "inactive"})) == ["Bob"]
    combined = {"league": league.pk, "q": "an", "status": "active"}
    assert referee_names(client.get(url, combined)) == ["Ann"]
    active = client.get(url, {"status": "active"})
    assert active.context["count_label"] == "2 of 3 referees"
    assert "2 of 3 referees" in active.content.decode()

    # A full name, in either order.
    assert referee_names(client.get(url, {"q": "Ann Archer"})) == ["Ann"]
    assert referee_names(client.get(url, {"q": "archer ann"})) == ["Ann"]
    assert referee_names(client.get(url, {"q": "Archer, Ann"})) == ["Ann"]
    assert referee_names(client.get(url, {"q": "an ban"})) == ["Bob"]
    assert referee_names(client.get(url, {"q": "Ann Carter"})) == []

    # Invalid values are ignored.
    foreign = LeagueFactory()
    response = client.get(url, {"league": foreign.pk, "status": "bogus", "q": ""})
    assert referee_names(response) == ["Ann", "Bob", "Cid"]
    assert client.get(url, {"league": str(2**63), "q": "", "status": ""}).status_code == 200

    empty = client.get(url, {"q": "zzz"})
    assert referee_names(empty) == []
    assert "No referees match" in empty.content.decode()


def test_saved_filters_come_back_with_chips_and_a_carried_next(
    client_for, tournament, league, referees
):
    client = client_for("host")
    url = referees_url(tournament)
    first = client.get(url, {"league": league.pk, "q": "", "status": "active"})
    assert "Showing your saved filter" not in first.content.decode()

    again = client.get(url)  # bare request restores
    html = again.content.decode()
    assert referee_names(again) == ["Ann"]
    assert "Showing your saved filter" in html
    assert "Clear filters" in html
    assert 'href="?clear=1"' in html or f'href="{url}?clear=1"' in html
    assert "just now" in html  # saved a moment ago

    cleared = client.get(url, {"clear": 1})
    assert "Showing your saved filter" not in cleared.content.decode()
    assert referee_names(cleared) == ["Ann", "Bob", "Cid"]
    assert not UserPreference.objects.exists()
    # The form submits every field and no clear.
    for name in ("league", "q", "status"):
        assert f'name="{name}"' in cleared.content.decode()
    assert 'name="clear"' not in cleared.content.decode()

    # Dropping a chip keeps the other values and submits every spec field.
    client.get(url, {"league": league.pk, "q": "an", "status": "active"})
    html = client.get(url).content.decode()
    assert 'href="?league=&amp;q=an&amp;status=active"' in html
    assert f'href="?league={league.pk}&amp;q=an&amp;status="' in html
    assert f'href="?league={league.pk}&amp;q=&amp;status=active"' in html

    # ``next`` survives filtering, as a carried value and never as a saved filter field.
    back = "/t/somewhere/matches/"
    params = {"league": league.pk, "q": "an", "status": "active", "next": back}
    html = client.get(url, params).content.decode()
    assert f'href="{back}">&larr; Back' in html
    assert f'<input type="hidden" name="next" value="{back}">' in _filter_bar(html)
    quoted = "next=%2Ft%2Fsomewhere%2Fmatches%2F"
    bar = _filter_bar(html)
    assert bar.count(quoted) == 4  # three chips and the clear link
    assert f'href="?clear=1&amp;{quoted}"' in bar or f'href="{url}?clear=1&amp;{quoted}"' in bar
    (pref,) = UserPreference.objects.all()
    assert set(pref.value) == {"league", "q", "status"}
    # A bare restore with only ``next`` keeps the saved filter and the Back link.
    restored = client.get(url, {"next": back})
    assert referee_names(restored) == ["Ann"]
    assert "Showing your saved filter" in restored.content.decode()
    assert f'href="{back}">&larr; Back' in restored.content.decode()
    # An unsafe ``next`` is not carried.
    unsafe = client.get(url, {"q": "an", "next": "https://evil.example/"}).content.decode()
    assert "evil.example" not in _filter_bar(unsafe)

    # The sidebar dots show which lists carry a saved filter.
    def dots(path):
        html = client.get(path).content.decode()
        side = html[html.index('<aside class="sidebar"') :]
        side = side[: side.index("</aside>")]
        return side.count('class="dot"')

    client.get(url, {"clear": 1})
    assert dots(teams_url(tournament)) == 0
    client.get(url, {"status": "active"})
    # Soccer and Tournament management both link to the filtered referee list.
    assert dots(teams_url(tournament)) == 2
    client.get(teams_url(tournament), {"q": "x"})
    assert dots(teams_url(tournament)) == 3
    client.get(url, {"clear": 1})
    assert dots(teams_url(tournament)) == 1

    # An anonymous visitor's filter is not saved (the lists are closed to the public).
    anon = client_for("anon")
    schedule = reverse("soccer:schedule", kwargs={"slug": tournament.slug})
    assert anon.get(schedule, {"league": league.abbrev}).context["filters"] == {
        "league": [league.abbrev]
    }
    state = anon.get(schedule).context["state"]
    assert state.values == {}
    assert not state.restored


def _filter_bar(html):
    """The filter bar alone: the page chrome also repeats the current URL."""
    return html[
        html.index('<div class="fbar') : html.index("</form>", html.index('<div class="fbar'))
    ]


def test_team_filters_narrow_the_list_and_regions_are_staff_only(client_for, tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="VS", name="Vision")
    TeamFactory(league=league, name="Alpha Bots", regions=["slovakia"])
    TeamFactory(league=league, name="Beta Bots", regions=["germany"])
    TeamFactory(league=other, name="Gamma Bots", regions=["austria", "germany"])
    client = client_for("host")
    url = teams_url(tournament)

    assert team_names(client.get(url)) == ["Alpha Bots", "Beta Bots", "Gamma Bots"]
    assert team_names(client.get(url, {"league": other.pk})) == ["Gamma Bots"]
    assert team_names(client.get(url, {"q": "beta"})) == ["Beta Bots"]
    assert team_names(client.get(url, {"region": "germany"})) == ["Beta Bots", "Gamma Bots"]
    both = client.get(url, {"region": "germany", "league": league.pk})
    assert team_names(both) == ["Beta Bots"]
    # Only the league panels that still have teams are rendered.
    assert [lg.abbrev for lg, _, _caps in both.context["teams_by_league"]] == ["IR"]
    # France is not among the teams: ignored; the choices are those present.
    response = client.get(url, {"region": "france"})
    assert len(team_names(response)) == 3
    assert [slug for slug, _ in response.context["region_choices"]] == [
        "austria",
        "germany",
        "slovakia",
    ]

    # Regions are staff-only data: neither the choices nor the filter reveal them. The team
    # lists are not public (core.mixins.PUBLIC_PAGES): a linked referee is the low role.
    referee = client_for("referee")
    response = referee.get(url, {"region": "germany"})
    assert len(team_names(response)) == 3
    assert response.context["region_choices"] == []
    assert "Germany" not in response.content.decode()
    assert referee.get(url).context["count_label"] == "3 teams"
    assert referee.get(url, {"q": "alpha"}).context["count_label"] == "1 of 3 teams"


@pytest.fixture
def inspected(tournament, league):
    """Four teams on an inspected league: one ok, one failed, one unfinished, one untouched."""
    LeagueInspectionFactory(league=league, robots_per_team=1)
    # "Today" is the tournament's date, as the view computes it, not the process's UTC date.
    today = timezone.now().astimezone(zoneinfo.ZoneInfo(tournament.timezone)).date()
    teams = {}
    for name, result in (
        ("Ok", "pass"),
        ("Failed", "fail"),
        ("Missing", None),
        ("Untouched", None),
    ):
        teams[name] = TeamFactory(league=league, name=name)
        if name != "Untouched":
            robot = RobotFactory(team=teams[name], number=1)
            if result:
                InspectionFactory(robot=robot, result=result, inspection_date=today)
    return teams


def test_the_inspection_filter_narrows_for_inspectors_of_inspected_leagues(
    client_as, tournament, league, inspected
):
    inspector = client_as("inspector")
    url = teams_url(tournament)
    for value, expected in [
        ("ok", ["Ok"]),
        ("failed", ["Failed"]),
        ("missing", ["Missing", "Untouched"]),
        ("not_ok", ["Failed", "Missing", "Untouched"]),
    ]:
        response = inspector.get(url, {"league": league.pk, "inspection": value})
        assert response.context["show_inspection"] is True, value
        assert sorted(team_names(response)) == sorted(expected), value
        assert 'name="inspection"' in response.content.decode(), value

    plain = LeagueFactory(tournament=tournament, abbrev="VS", name="Vision")  # no profile
    rescue = LeagueFactory(tournament=tournament, abbrev="RS", name="Rescue", league_type="rescue")
    TeamFactory(league=plain, name="Plain")
    TeamFactory(league=rescue, name="Rescuer")
    assert not LeagueInspection.objects.filter(league__in=[plain, rescue]).exists()

    def control_shown(role, **params):
        response = client_as(role).get(url, {"inspection": "failed", **params})
        shown = 'name="inspection"' in response.content.decode()
        assert shown == response.context["show_inspection"]
        return shown, team_names(response)

    # A referee holds no inspection.record, so no filter either: the value is ignored.
    shown, names = control_shown("referee", league=league.pk)
    assert shown is False
    assert len(names) == 4
    assert control_shown("inspector")[0] is False  # all leagues
    assert control_shown("inspector", league=plain.pk) == (False, ["Plain"])
    assert control_shown("inspector", league=rescue.pk) == (False, ["Rescuer"])

    # A rescue league with inspection points gets it, for a rescue inspector.
    rescue_inspected = LeagueFactory(
        tournament=tournament, abbrev="RI", name="Rescue Inspected", league_type="rescue"
    )
    LeagueInspectionFactory(league=rescue_inspected, category="rescue_line", robots_per_team=1)
    TeamFactory(league=rescue_inspected, name="Inspected Rescuer")
    user = UserFactory()
    give_permission(user, tournament, "rescue.inspector")
    client = Client()
    client.force_login(user)
    params = {"league": rescue_inspected.pk, "inspection": "failed"}
    response = client.get(url, params)
    assert response.context["show_inspection"] is True
    assert 'name="inspection"' in response.content.decode()
    assert team_names(response) == []  # the untouched team is "missing", not "failed"
    response = client.get(url, {**params, "inspection": "missing"})
    assert team_names(response) == ["Inspected Rescuer"]
    assert response.context["teams_by_league"][0][1][0].inspection_status == "missing"

    # "Today" is the tournament's date: a pass on another day is not "ok today".
    robot = inspected["Ok"].robots.get()
    with unlogged_writes("test data: an inspection from another day"):
        robot.inspections.update(inspection_date=datetime.date(2001, 1, 1))
    response = inspector.get(url, {"league": league.pk, "inspection": "ok"})
    assert team_names(response) == []
