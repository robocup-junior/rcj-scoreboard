"""#402 follow-up: the interview, sportsmanship and community scores, entered on the Overall tab
of the Soccer Ranking page (committee and host only)."""

from decimal import Decimal
from unittest import mock

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.archive import TournamentArchived
from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from soccer.models import AwardScore
from soccer.results import award_ranking as ar
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")


@pytest.fixture
def teams(league):
    return [TeamFactory(league=league, name=f"Team {i}") for i in range(3)]


def _url(league):
    return reverse("soccer:ranking_overall", kwargs={"slug": league.tournament.slug})


def _as(client, league, role):
    person = UserFactory()
    give_permission(person, league.tournament, role)
    client.force_login(person)
    return person


def _host(client, league):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    client.force_login(host)
    return host


def _form(league, teams, **cells):
    """POST data: every cell with its loaded value; ``cells`` maps ``<index>_<criterion>`` to the
    new value (orig values default to blank)."""
    data = {"action": "save_scores", "league": league.pk}
    for index, team in enumerate(teams):
        for key in ("interview", "sportsmanship", "community"):
            data[f"orig_{team.pk}_{key}"] = ""
            data[f"score_{team.pk}_{key}"] = cells.pop(f"{index}_{key}", "")
    return data


def _save(client, league, teams, **cells):
    return client.post(_url(league), _form(league, teams, **cells))


def _state_form(league, teams, **cells):
    """POST data as the page would send it now: every cell with its stored value as ``orig`` and
    as the score, except the ``<index>_<criterion>`` cells given."""
    data = {"action": "save_scores", "league": league.pk}
    for index, team in enumerate(teams):
        for key in ("interview", "sportsmanship", "community"):
            stored = AwardScore.objects.filter(team=team, criterion=key).first()
            current = "" if stored is None else str(stored.points)
            data[f"orig_{team.pk}_{key}"] = current
            data[f"score_{team.pk}_{key}"] = cells.pop(f"{index}_{key}", current)
    return data


def test_scores_are_saved_audited_written_only_when_changed_and_guarded(
    client, league, teams, edit_graph
):
    person = _as(client, league, "soccer.committee")
    response = _save(
        client, league, teams, **{"0_interview": "3", "0_sportsmanship": "2,5", "1_community": "5"}
    )
    assert response.status_code == 302
    first, second = teams[0], teams[1]
    assert AwardScore.objects.get(team=first, criterion="interview").points == 3
    assert AwardScore.objects.get(team=first, criterion="sportsmanship").points == Decimal("2.5")
    # The saved scores are in the ranking at once and audited.
    rows = {row.team.pk: row for row in ar.award_ranking(league).rows}
    assert rows[first.pk].total == Decimal("5.5")
    assert rows[second.pk].total == 5
    entries = LogEntry.objects.get_for_model(AwardScore).filter(action=LogEntry.Action.CREATE)
    assert entries.count() == 3
    assert {e.actor_id for e in entries} == {person.pk}

    # Only changed cells are written, and a clear deletes.
    data = _state_form(league, teams, **{"1_community": ""})
    assert client.post(_url(league), data).status_code == 302
    assert AwardScore.objects.get(team=first, criterion="interview").points == 3
    assert not AwardScore.objects.filter(team=second).exists()
    assert LogEntry.objects.get_for_model(AwardScore).filter(action=LogEntry.Action.DELETE).count()
    assert (
        not LogEntry.objects.get_for_model(AwardScore)
        .filter(action=LogEntry.Action.UPDATE)
        .exists()
    )

    # A stale cell is not overwritten: it was saved meanwhile.
    stale = _state_form(league, teams, **{"2_interview": "1"})
    AwardScore.objects.create(team=teams[2], criterion="interview", points=4)
    response = client.post(_url(league), stale)
    assert AwardScore.objects.get(team=teams[2], criterion="interview").points == 4
    assert response.status_code == 409
    assert b"data-stale-reload" in response.content
    assert "1" in response.context["settings"].values()

    # Bad values save nothing (and answer the message to a script).
    saved = AwardScore.objects.count()
    for bad in ("abc", "-1", "6", "nan"):
        data = _state_form(league, teams, **{"1_interview": bad, "1_community": "4"})
        assert client.post(_url(league), data).status_code == 302
        assert client.get(_url(league)).status_code == 200
    assert AwardScore.objects.count() == saved
    data = _state_form(league, teams, **{"1_interview": "6"})
    response = client.post(_url(league), data, headers={"Accept": "application/json"})
    assert response.status_code == 400
    assert "outside 0 to 5" in response.json()["error"]

    # An archive that lands after dispatch is caught on the locked row (#213).
    with mock.patch(
        "soccer.results.ranking_page.lock_tournament",
        side_effect=TournamentArchived(league.tournament),
    ):
        response = client.post(_url(league), _state_form(league, teams, **{"1_interview": "3"}))
    assert response.status_code == 423
    assert AwardScore.objects.count() == saved

    # A lowered maximum does not block saving other cells.
    edit_graph(league, hand={"interview": 2})
    assert (
        client.post(_url(league), _state_form(league, teams, **{"1_interview": "2"})).status_code
        == 302
    )
    assert AwardScore.objects.get(team=second, criterion="interview").points == 2
    # The highest score is the typed-in node's maximum in the league's graph.
    _host(client, league)
    edit_graph(league, hand={"interview": 10})
    assert (
        client.post(_url(league), _state_form(league, teams, **{"1_interview": "11"})).status_code
        == 302
    )
    assert AwardScore.objects.get(team=second, criterion="interview").points == 2  # 11 is above 10
    assert (
        client.post(_url(league), _state_form(league, teams, **{"1_interview": "7"})).status_code
        == 302
    )
    assert AwardScore.objects.get(team=second, criterion="interview").points == 7


def test_a_conflicted_team_is_read_only_for_the_committee_and_warned_about_for_the_host(
    client, league, teams
):
    member = _as(client, league, "soccer.committee")
    teams[0].contacts.create(email=member.email, kind="mentor")
    assert (
        _save(client, league, teams, **{"0_interview": "3", "1_interview": "2"}).status_code == 302
    )
    assert not AwardScore.objects.filter(team=teams[0]).exists()
    assert AwardScore.objects.filter(team=teams[1]).exists()
    assert "Conflict of interest" in client.get(_url(league)).content.decode()
    host = _host(client, league)
    teams[0].contacts.create(email=host.email, kind="mentor")
    page = client.get(_url(league)).content.decode()
    assert "disabled" not in page.split(teams[0].name, 1)[1].split("</tr>", 1)[0]
    data = _state_form(league, teams, **{"0_interview": "3"})
    assert client.post(_url(league), data).status_code == 302
    assert AwardScore.objects.filter(team=teams[0], criterion="interview").exists()
    entries = {
        e.object_pk: e
        for e in LogEntry.objects.get_for_model(AwardScore).filter(action=LogEntry.Action.CREATE)
    }
    conflicted = AwardScore.objects.get(team=teams[0])
    other = AwardScore.objects.get(team=teams[1])
    assert entries[str(conflicted.pk)].additional_data["conflict"]
    assert "conflict" not in entries[str(other.pk)].additional_data
