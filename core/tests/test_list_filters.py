"""Filter bar and saved per-user filters on the Referees and Teams lists (#263)."""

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


def test_referee_filters_narrow_list(client_for, tournament, league, referees):
    client = client_for("host")
    url = referees_url(tournament)

    assert referee_names(client.get(url)) == ["Ann", "Bob", "Cid"]
    assert referee_names(client.get(url, {"league": league.pk})) == ["Ann", "Bob"]
    # Substring of the first or the last name, case-insensitive.
    assert referee_names(client.get(url, {"q": "AN"})) == ["Ann", "Bob"]
    assert referee_names(client.get(url, {"q": "carter"})) == ["Cid"]
    assert referee_names(client.get(url, {"status": "active"})) == ["Ann", "Cid"]
    assert referee_names(client.get(url, {"status": "inactive"})) == ["Bob"]
    combined = {"league": league.pk, "q": "an", "status": "active"}
    assert referee_names(client.get(url, combined)) == ["Ann"]


def test_referee_search_matches_a_full_name(client_for, tournament, referees):
    client = client_for("host")
    url = referees_url(tournament)

    assert referee_names(client.get(url, {"q": "Ann Archer"})) == ["Ann"]
    assert referee_names(client.get(url, {"q": "archer ann"})) == ["Ann"]
    assert referee_names(client.get(url, {"q": "Archer, Ann"})) == ["Ann"]
    assert referee_names(client.get(url, {"q": "an ban"})) == ["Bob"]
    assert referee_names(client.get(url, {"q": "Ann Carter"})) == []


def test_referee_filter_ignores_invalid_values(client_for, tournament, referees):
    client = client_for("host")
    foreign = LeagueFactory()
    response = client.get(
        referees_url(tournament), {"league": foreign.pk, "status": "bogus", "q": ""}
    )
    assert referee_names(response) == ["Ann", "Bob", "Cid"]


def test_referee_filter_empty_result_message(client_for, tournament, referees):
    response = client_for("host").get(referees_url(tournament), {"q": "zzz"})
    assert referee_names(response) == []
    assert "No referees match" in response.content.decode()


def test_team_filters_narrow_list(client_for, tournament, league):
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


def test_team_region_choices_are_those_present(client_for, tournament, league):
    TeamFactory(league=league, name="Alpha", regions=["slovakia"])
    TeamFactory(league=league, name="Beta", regions=["germany"])
    response = client_for("host").get(teams_url(tournament), {"region": "france"})
    assert team_names(response) == ["Alpha", "Beta"]  # France is not among the teams: ignored
    assert [slug for slug, _ in response.context["region_choices"]] == ["germany", "slovakia"]


def test_team_regions_are_not_offered_or_filterable_without_the_affiliation_right(
    client_for, tournament, league
):
    """Regions are staff-only data: neither the choices nor the filter reveal them."""
    TeamFactory(league=league, name="Alpha", regions=["slovakia"])
    TeamFactory(league=league, name="Beta", regions=["germany"])
    # The team lists are not public (core.mixins.PUBLIC_PAGES): a linked referee is the low role.
    for role in ("referee",):
        response = client_for(role).get(teams_url(tournament), {"region": "germany"})
        assert team_names(response) == ["Alpha", "Beta"]
        assert response.context["region_choices"] == []
        assert "Germany" not in response.content.decode()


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


@pytest.mark.parametrize(
    "value, expected",
    [
        ("ok", ["Ok"]),
        ("failed", ["Failed"]),
        ("missing", ["Missing", "Untouched"]),
        ("not_ok", ["Failed", "Missing", "Untouched"]),
    ],
)
def test_inspection_filter_narrows_for_inspectors(
    client_as, tournament, league, inspected, value, expected
):
    response = client_as("inspector").get(
        teams_url(tournament), {"league": league.pk, "inspection": value}
    )
    assert response.context["show_inspection"] is True
    assert sorted(team_names(response)) == sorted(expected)
    assert 'name="inspection"' in response.content.decode()


def test_inspection_filter_only_for_inspectors_on_inspected_soccer_league(
    client_as, tournament, league, inspected
):
    plain = LeagueFactory(tournament=tournament, abbrev="VS", name="Vision")  # no profile
    rescue = LeagueFactory(tournament=tournament, abbrev="RS", name="Rescue", league_type="rescue")
    TeamFactory(league=plain, name="Plain")
    TeamFactory(league=rescue, name="Rescuer")
    assert not LeagueInspection.objects.filter(league__in=[plain, rescue]).exists()
    url = teams_url(tournament)

    def control_shown(role, **params):
        response = client_as(role).get(url, {"inspection": "failed", **params})
        shown = 'name="inspection"' in response.content.decode()
        assert shown == response.context["show_inspection"]
        return shown, team_names(response)

    inspector_shown, inspector_teams = control_shown("inspector", league=league.pk)
    assert inspector_shown is True
    assert inspector_teams == ["Failed"]
    # not_ok = failed + missing is covered by the parametrized test; hidden cases below.
    # A scorer (what an EDITOR became) holds no inspection.record, so no filter either.
    for role in ("referee",):
        shown, names = control_shown(role, league=league.pk)
        assert shown is False
        assert len(names) == 4  # the inspection value is ignored, not applied
    assert control_shown("inspector")[0] is False  # all leagues
    shown, names = control_shown("inspector", league=plain.pk)
    assert (shown, names) == (False, ["Plain"])
    shown, names = control_shown("inspector", league=rescue.pk)
    assert (shown, names) == (False, ["Rescuer"])


def test_rescue_league_with_inspection_points_gets_the_inspection_filter(tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RS", name="Rescue", league_type="rescue")
    LeagueInspectionFactory(league=rescue, category="rescue_line", robots_per_team=1)
    TeamFactory(league=rescue, name="Rescuer")
    user = UserFactory()
    give_permission(user, tournament, "rescue.inspector")
    client = Client()
    client.force_login(user)
    response = client.get(teams_url(tournament), {"league": rescue.pk, "inspection": "failed"})
    assert response.context["show_inspection"] is True
    assert 'name="inspection"' in response.content.decode()
    assert team_names(response) == []  # the untouched team is "missing", not "failed"
    response = client.get(teams_url(tournament), {"league": rescue.pk, "inspection": "missing"})
    assert team_names(response) == ["Rescuer"]
    assert response.context["teams_by_league"][0][1][0].inspection_status == "missing"


def test_inspection_status_uses_todays_date_in_tournament_zone(
    client_as, tournament, league, inspected
):
    import datetime

    robot = inspected["Ok"].robots.get()
    with unlogged_writes("test data: an inspection from another day"):
        robot.inspections.update(inspection_date=datetime.date(2001, 1, 1))
    response = client_as("inspector").get(
        teams_url(tournament), {"league": league.pk, "inspection": "ok"}
    )
    assert team_names(response) == []  # a pass on another day is not "ok today"


def test_restored_banner_rendered(client_for, tournament, league, referees):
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


def test_chip_links_carry_the_other_fields(client_for, tournament, league, referees):
    client = client_for("host")
    url = referees_url(tournament)
    client.get(url, {"league": league.pk, "q": "an", "status": "active"})
    html = client.get(url).content.decode()

    # Dropping the league chip keeps the other values and submits every spec field.
    assert 'href="?league=&amp;q=an&amp;status=active"' in html
    assert f'href="?league={league.pk}&amp;q=an&amp;status="' in html
    assert f'href="?league={league.pk}&amp;q=&amp;status=active"' in html


def test_form_submits_every_field_and_no_clear(client_for, tournament, league, referees):
    html = client_for("host").get(referees_url(tournament)).content.decode()
    for name in ("league", "q", "status"):
        assert f'name="{name}"' in html
    assert 'name="clear"' not in html
    assert ">Filter</button>" in html  # no-JS fallback


def test_import_button_kept(client_for, tournament):
    html = client_for("host").get(referees_url(tournament)).content.decode()
    assert "Import CSV" in html


def test_anonymous_filter_is_not_saved(client_for, tournament, league):
    # The lists are closed to the public (core.mixins.PUBLIC_PAGES): the public schedule filters.
    client = client_for("anon")
    url = reverse("soccer:schedule", kwargs={"slug": tournament.slug})
    assert client.get(url, {"league": league.abbrev}).context["filters"] == {
        "league": [league.abbrev]
    }
    state = client.get(url).context["state"]
    assert state.values == {}
    assert not state.restored


def test_sidebar_dot(client_for, tournament, league, referees):
    client = client_for("host")

    def dots(path):
        html = client.get(path).content.decode()
        side = html[html.index('<aside class="sidebar"') :]
        side = side[: side.index("</aside>")]
        return side.count('class="dot"')

    assert dots(teams_url(tournament)) == 0
    client.get(referees_url(tournament), {"status": "active"})
    # Soccer and Tournament management both link to the filtered referee list.
    assert dots(teams_url(tournament)) == 2
    client.get(teams_url(tournament), {"q": "x"})
    assert dots(teams_url(tournament)) == 3
    client.get(referees_url(tournament), {"clear": 1})
    assert dots(teams_url(tournament)) == 1


def test_count_label(client_for, tournament, league, referees):
    client = client_for("host")
    url = referees_url(tournament)
    assert client.get(url).context["count_label"] == "3 referees"
    assert client.get(url, {"status": "active"}).context["count_label"] == "2 of 3 referees"
    assert "2 of 3 referees" in client.get(url, {"status": "active"}).content.decode()


def test_team_count_label(client_for, tournament, league):
    TeamFactory(league=league, name="One")
    TeamFactory(league=league, name="Two")
    client = client_for("referee")
    assert client.get(teams_url(tournament)).context["count_label"] == "2 teams"
    assert client.get(teams_url(tournament), {"q": "one"}).context["count_label"] == "1 of 2 teams"


def _filter_bar(html):
    """The filter bar alone: the page chrome also repeats the current URL."""
    return html[
        html.index('<div class="fbar') : html.index("</form>", html.index('<div class="fbar'))
    ]


def test_next_survives_filtering_on_the_referee_list(client_for, tournament, league, referees):
    client = client_for("host")
    url = referees_url(tournament)
    back = "/t/somewhere/matches/"
    client.get(url, {"league": league.pk, "q": "an", "status": "active", "next": back})

    html = client.get(
        url, {"league": league.pk, "q": "an", "status": "active", "next": back}
    ).content.decode()
    assert f'href="{back}">&larr; Back' in html
    assert f'<input type="hidden" name="next" value="{back}">' in _filter_bar(html)
    quoted = "next=%2Ft%2Fsomewhere%2Fmatches%2F"
    bar = _filter_bar(html)
    assert bar.count(quoted) == 4  # three chips and the clear link
    assert f'href="?clear=1&amp;{quoted}"' in bar or f'href="{url}?clear=1&amp;{quoted}"' in bar

    # ``next`` is a carried value, never a saved filter field.
    (pref,) = UserPreference.objects.all()
    assert set(pref.value) == {"league", "q", "status"}

    # A bare restore with only ``next`` keeps the saved filter and the Back link.
    restored = client.get(url, {"next": back})
    assert referee_names(restored) == ["Ann"]
    assert "Showing your saved filter" in restored.content.decode()
    assert f'href="{back}">&larr; Back' in restored.content.decode()


def test_unsafe_next_is_not_carried_by_the_filter_bar(client_for, tournament, league, referees):
    html = (
        client_for("host")
        .get(referees_url(tournament), {"q": "an", "next": "https://evil.example/"})
        .content.decode()
    )
    assert "evil.example" not in _filter_bar(html)


def test_oversized_league_id_is_ignored(host_client, tournament, league):
    response = host_client.get(
        reverse("tournament:referee_list", kwargs={"slug": tournament.slug}),
        {"league": str(2**63), "q": "", "status": ""},
    )
    assert response.status_code == 200
