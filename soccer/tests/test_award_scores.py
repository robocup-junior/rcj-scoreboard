"""#402 follow-up: the interview, sportsmanship and community score entry page."""

from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from soccer import award_ranking as ar
from soccer.models import AwardScore

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")


@pytest.fixture
def teams(league):
    return [TeamFactory(league=league, name=f"Team {i}") for i in range(3)]


def _url(league):
    return reverse("soccer:award_scores", kwargs={"slug": league.tournament.slug, "abbrev": "SOC"})


def _as(client, league, role):
    person = UserFactory()
    StaffGrant.objects.create(user=person, tournament=league.tournament, role=role)
    client.force_login(person)
    return person


def _form(teams, **cells):
    """POST data: every cell with its loaded value; ``cells`` maps ``<index>_<criterion>`` to the
    new value (orig values default to blank)."""
    data = {}
    for index, team in enumerate(teams):
        for key in ("interview", "sportsmanship", "community"):
            data[f"orig_{team.pk}_{key}"] = ""
            data[f"score_{team.pk}_{key}"] = cells.pop(f"{index}_{key}", "")
    return data


def test_reviewer_and_committee_can_open_it_others_cannot(client, league, teams):
    for role in ("soccer.reviewer", "soccer.committee"):
        _as(client, league, role)
        assert client.get(_url(league)).status_code == 200
    _as(client, league, "soccer.scorekeeper")
    assert client.get(_url(league)).status_code == 403
    client.logout()
    assert client.get(_url(league)).status_code in (302, 403, 404)


def test_a_rescue_league_has_no_page(client):
    rescue = LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="rescue")
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=rescue.tournament, role="host")
    client.force_login(host)
    assert client.get(_url(rescue)).status_code == 404


def test_saved_scores_are_in_the_ranking_at_once_and_audited(client, league, teams):
    person = _as(client, league, "soccer.reviewer")
    data = _form(teams, **{"0_interview": "3", "0_sportsmanship": "2,5", "1_community": "5"})
    assert client.post(_url(league), data).status_code == 302
    first, second = teams[0], teams[1]
    assert AwardScore.objects.get(team=first, criterion="interview").points == 3
    assert AwardScore.objects.get(team=first, criterion="sportsmanship").points == Decimal("2.5")
    ranking = ar.award_ranking(league)
    rows = {row.team.pk: row for row in ranking.rows}
    assert rows[first.pk].total == Decimal("5.5")
    assert rows[second.pk].total == 5
    entries = LogEntry.objects.get_for_model(AwardScore).filter(action=LogEntry.Action.CREATE)
    assert entries.count() == 3
    assert {e.actor_id for e in entries} == {person.pk}


def test_only_changed_cells_are_written_and_a_clear_deletes(client, league, teams):
    AwardScore.objects.create(team=teams[0], criterion="interview", points=4)
    AwardScore.objects.create(team=teams[1], criterion="interview", points=2)
    data = _form(teams)
    for team, orig in ((teams[0], "4"), (teams[1], "2")):
        data[f"orig_{team.pk}_interview"] = orig
        data[f"score_{team.pk}_interview"] = orig
    data[f"score_{teams[1].pk}_interview"] = ""  # clear
    _as(client, league, "soccer.committee")
    assert client.post(_url(league), data).status_code == 302
    assert AwardScore.objects.get(team=teams[0], criterion="interview").points == 4
    assert not AwardScore.objects.filter(team=teams[1]).exists()
    assert LogEntry.objects.get_for_model(AwardScore).filter(action=LogEntry.Action.DELETE).count()
    assert (
        not LogEntry.objects.get_for_model(AwardScore)
        .filter(action=LogEntry.Action.UPDATE)
        .exists()
    )


def test_a_stale_cell_is_not_overwritten(client, league, teams):
    AwardScore.objects.create(team=teams[0], criterion="interview", points=4)  # saved meanwhile
    data = _form(teams, **{"0_interview": "1"})  # the page was loaded when it was blank
    _as(client, league, "soccer.reviewer")
    response = client.post(_url(league), data, follow=True)
    assert AwardScore.objects.get(team=teams[0], criterion="interview").points == 4
    assert "not overwritten" in response.content.decode()


def test_bad_values_save_nothing(client, league, teams):
    _as(client, league, "soccer.reviewer")
    for bad in ("abc", "-1", "6", "nan"):
        data = _form(teams, **{"0_interview": bad, "1_community": "4"})
        assert client.post(_url(league), data).status_code == 400
    assert not AwardScore.objects.exists()


def test_a_conflicted_team_is_read_only_for_the_reviewer_but_not_the_host(client, league, teams):
    reviewer = _as(client, league, "soccer.reviewer")
    teams[0].contacts.create(email=reviewer.email, kind="mentor")
    data = _form(teams, **{"0_interview": "3", "1_interview": "2"})
    assert client.post(_url(league), data).status_code == 302
    assert not AwardScore.objects.filter(team=teams[0]).exists()
    assert AwardScore.objects.filter(team=teams[1]).exists()
    assert "Conflict of interest" in client.get(_url(league)).content.decode()
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    teams[0].contacts.create(email=host.email, kind="mentor")
    client.force_login(host)
    assert client.post(_url(league), data).status_code == 302
    assert AwardScore.objects.filter(team=teams[0], criterion="interview").exists()


def test_archived_tournament_refuses_and_writes_nothing(client, league, teams):
    _as(client, league, "soccer.committee")
    league.tournament.is_archived = True
    league.tournament.save()
    assert client.post(_url(league), _form(teams, **{"0_interview": "3"})).status_code == 423
    assert not AwardScore.objects.exists()


def test_archive_that_lands_after_dispatch_is_caught_on_the_locked_row(client, league, teams):
    """The archive re-check on the locked tournament row, as for the other writers (#213)."""
    from unittest import mock

    from core.archive import TournamentArchived

    _as(client, league, "soccer.committee")
    with mock.patch(
        "soccer.views.award_ranking.lock_tournament",
        side_effect=TournamentArchived(league.tournament),
    ):
        response = client.post(_url(league), _form(teams, **{"0_interview": "3"}))
    assert response.status_code == 423
    assert not AwardScore.objects.exists()


def test_lock_order_is_tournament_first(client, league, teams):
    from unittest import mock

    from soccer.views import award_ranking as module

    calls = []
    real = module.lock_tournament

    def spy(*args, **kwargs):
        calls.append("tournament")
        return real(*args, **kwargs)

    _as(client, league, "soccer.committee")
    with mock.patch.object(module, "lock_tournament", spy):
        client.post(_url(league), _form(teams, **{"0_interview": "3"}))
    assert calls == ["tournament"]
