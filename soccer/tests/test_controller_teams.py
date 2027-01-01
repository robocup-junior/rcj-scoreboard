"""What the game controllers call the teams: the list they load, and what they send."""

import json

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from soccer.models import ControllerTeam
from soccer.services import controller_teams
from soccer.tests.live_controller import mint

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    cache.clear()


@pytest.fixture
def feed(tournament, host):
    return mint(tournament, host)


@pytest.fixture
def teams(league):
    return TeamFactory(league=league, name="Alpha"), TeamFactory(league=league, name="Bravo")


@pytest.fixture
def say(client, feed):
    """A machine sends what its program calls a team."""

    def put(team, *, secret=feed[1], **said):
        return client.put(
            reverse("live_api:team", args=[getattr(team, "pk", team)]),
            json.dumps({"controller": "gc"} | said),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {secret}",
        )

    return put


@pytest.fixture
def listed(client, feed):
    def get(controller="gc", secret=feed[1], **headers):
        url = reverse("live_api:matches") + f"?controller={controller}"
        return client.get(url, HTTP_AUTHORIZATION=f"Bearer {secret}", **headers)

    return get


def _known(response):
    return {team["name"]: team["controller_team"] for team in response.json()["teams"]}


def test_what_one_machine_says_reaches_the_others_of_its_program(say, listed, teams, host):
    alpha, _ = teams
    first = listed()
    assert _known(first) == {"Alpha": None, "Bravo": None}
    assert listed(HTTP_IF_NONE_MATCH=first["ETag"]).status_code == 304

    extra = {"ip": "192.0.2.4", "colors": ["blue", "red"]}
    said = {"name": "Alpha Bots", "number": 8, "extra": extra}
    answer = say(alpha, **said)
    assert (answer.status_code, answer.json()) == (200, {"ok": True, "controller_team": said})
    again = listed(HTTP_IF_NONE_MATCH=first["ETag"])
    assert (again.status_code, _known(again)["Alpha"]) == (200, said)
    assert _known(listed("another-program"))["Alpha"] is None
    entry = LogEntry.objects.get_for_model(ControllerTeam).get()
    assert (entry.actor, entry.additional_data["source"]) == (host, "live_feed")


def test_only_an_operator_changes_what_is_known(say, teams):
    """Two machines that disagree do not overwrite each other in turns."""
    alpha, bravo = teams
    say(alpha, name="Alpha Bots")
    assert say(alpha, name="ALPHA BOTS", number=8).status_code == 200  # adds the number
    known = {"name": "Alpha Bots", "number": 8, "extra": {}}
    assert say(alpha, name="Alfa").json() == {
        "ok": False,
        "reason": "differs",
        "controller_team": known,
    }
    assert say(alpha, number=8).json()["controller_team"] == known
    taken = say(bravo, name="alpha bots", number=9)
    assert (taken.status_code, taken.json()["reason"]) == (409, "taken")
    assert taken.json()["team"] == {"id": alpha.pk, "name": "Alpha"}

    assert say(bravo, name="alpha bots", number=9, replace=True).status_code == 200
    names = ControllerTeam.objects.order_by("team__name").values_list("team", "name", "number")
    assert list(names.all()) == [(alpha.pk, "", 8), (bravo.pk, "alpha bots", 9)]
    assert say(bravo, number=8, replace=True).status_code == 200
    assert list(names.all()) == [(bravo.pk, "alpha bots", 8)]


def test_a_token_reaches_only_the_teams_of_its_league(say, listed, tournament, host, teams):
    other = LeagueFactory(tournament=tournament)
    _, limited = mint(tournament, host, league=other)
    assert _known(listed(secret=limited)) == {}
    assert say(teams[0], name="A", secret=limited).status_code == 403
    assert say(TeamFactory(), name="A").status_code == 404
    tournament.is_archived = True
    tournament.save()
    assert say(teams[0], name="A").status_code == 423
    assert not ControllerTeam.objects.exists()


def test_an_organizer_removes_a_wrong_name(say, listed, host_client, tournament, teams):
    say(teams[0], name="Bravo Bots")
    row = ControllerTeam.objects.get()
    url = reverse("tournament:live_feed", kwargs={"slug": tournament.slug})
    host_client.post(url, {"action": "forget_team", "item": row.pk})
    assert _known(listed())["Alpha"] is None


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("key", "change"),
    [
        ("controller", {"controller": ""}),
        ("name", {"name": None}),
        ("name", {"name": "x" * 121}),
        ("number", {"number": 2**31}),
        ("number", {"number": True}),
        ("extra", {"extra": {"Key": 1}}),
        ("extra", {"extra": {"a": {"b": 1}}}),
        ("extra", {"extra": {"a": "x" * 2048}}),
        ("extra", {"extra": {f"k{n}": 1 for n in range(21)}}),
        ("replace", {"replace": 1}),
        ("__all__", {"name": "a\x00"}),
    ],
)
def test_a_malformed_body_has_its_error(key, change):
    assert set(controller_teams.parse({"controller": "gc", "name": "A"} | change)[1]) == {key}


@pytest.mark.sweep
def test_a_list_needs_the_name_of_the_program(listed):
    assert listed("").status_code == 400
