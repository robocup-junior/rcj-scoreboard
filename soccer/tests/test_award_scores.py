"""#402 follow-up: the interview, sportsmanship and community scores, entered on the Overall tab
of the Soccer Ranking page (committee and host only)."""

from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from soccer.models import AwardScore
from soccer.results import award_ranking as ar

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
    StaffGrant.objects.create(user=person, tournament=league.tournament, role=role)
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


def test_committee_and_host_can_open_it_reviewers_and_others_cannot(client, league, teams):
    for role in ("soccer.committee",):
        _as(client, league, role)
        assert client.get(_url(league)).status_code == 200
    _host(client, league)
    assert client.get(_url(league)).status_code == 200
    for role in ("soccer.reviewer", "soccer.inspector", "soccer.scorekeeper"):
        _as(client, league, role)
        assert client.get(_url(league)).status_code == 403
    client.logout()
    assert client.get(_url(league)).status_code in (302, 403, 404)


def test_a_reviewer_cannot_save_scores(client, league, teams):
    _as(client, league, "soccer.reviewer")
    assert _save(client, league, teams, **{"0_interview": "3"}).status_code == 403
    assert not AwardScore.objects.exists()


def test_saved_scores_are_in_the_ranking_at_once_and_audited(client, league, teams):
    person = _as(client, league, "soccer.committee")
    response = _save(
        client, league, teams, **{"0_interview": "3", "0_sportsmanship": "2,5", "1_community": "5"}
    )
    assert response.status_code == 302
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
    data = _form(league, teams)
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
    _as(client, league, "soccer.committee")
    # the page was loaded when the cell was blank
    response = client.post(_url(league), _form(league, teams, **{"0_interview": "1"}), follow=True)
    assert AwardScore.objects.get(team=teams[0], criterion="interview").points == 4
    assert "not overwritten" in response.content.decode()


def test_bad_values_save_nothing(client, league, teams):
    _as(client, league, "soccer.committee")
    for bad in ("abc", "-1", "6", "nan"):
        response = _save(client, league, teams, **{"0_interview": bad, "1_community": "4"})
        assert response.status_code == 302
        assert client.get(_url(league)).status_code == 200
    assert not AwardScore.objects.exists()


def test_bad_values_answer_the_message_to_a_script(client, league, teams):
    _as(client, league, "soccer.committee")
    data = _form(league, teams, **{"0_interview": "6"})
    response = client.post(_url(league), data, headers={"Accept": "application/json"})
    assert response.status_code == 400
    assert "outside 0 to 5" in response.json()["error"]


def test_a_conflicted_team_is_read_only_for_the_committee_but_not_the_host(client, league, teams):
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
    assert (
        _save(client, league, teams, **{"0_interview": "3", "1_interview": "2"}).status_code == 302
    )
    assert AwardScore.objects.filter(team=teams[0], criterion="interview").exists()


def test_archived_tournament_refuses_and_writes_nothing(client, league, teams):
    from django.utils import timezone

    _as(client, league, "soccer.committee")
    league.tournament.is_archived = True
    league.tournament.archived_at = timezone.now()
    league.tournament.save()
    assert _save(client, league, teams, **{"0_interview": "3"}).status_code == 423
    assert not AwardScore.objects.exists()


def test_archive_that_lands_after_dispatch_is_caught_on_the_locked_row(client, league, teams):
    """The archive re-check on the locked tournament row, as for the other writers (#213)."""
    from unittest import mock

    from core.archive import TournamentArchived

    _as(client, league, "soccer.committee")
    with mock.patch(
        "soccer.results.ranking_page.lock_tournament",
        side_effect=TournamentArchived(league.tournament),
    ):
        response = _save(client, league, teams, **{"0_interview": "3"})
    assert response.status_code == 423
    assert not AwardScore.objects.exists()


def test_lock_order_is_tournament_first(client, league, teams):
    from unittest import mock

    from soccer.results import ranking_page as module

    calls = []
    real = module.lock_tournament

    def spy(*args, **kwargs):
        calls.append("tournament")
        return real(*args, **kwargs)

    _as(client, league, "soccer.committee")
    with mock.patch.object(module, "lock_tournament", spy):
        _save(client, league, teams, **{"0_interview": "3"})
    assert calls == ["tournament"]


def _save_maxima(client, league, **maxima):
    return client.post(
        _url(league),
        {
            "action": "save_maxima",
            "league": league.pk,
            **{f"max_{k}": v for k, v in maxima.items()},
        },
    )


def test_the_maxima_default_to_13_5_3_5_and_a_host_can_change_them_per_league(
    client, league, teams
):
    assert ar.maxima_for(league) == {
        "documents": 13,
        "interview": 5,
        "sportsmanship": 3,
        "community": 5,
    }
    _host(client, league)
    assert _save(client, league, teams, **{"0_interview": "7"}).status_code == 302
    assert not AwardScore.objects.exists()  # 7 is above 5
    assert (
        _save_maxima(client, league, interview="10", sportsmanship="3", community="4,5").status_code
        == 302
    )
    assert ar.maxima_for(league) == {
        "documents": 13,
        "interview": 10,
        "sportsmanship": 3,
        "community": Decimal("4.5"),
    }
    assert _save(client, league, teams, **{"0_interview": "7"}).status_code == 302
    assert AwardScore.objects.get(team=teams[0], criterion="interview").points == 7
    other = LeagueFactory(tournament=league.tournament, abbrev="OTH", league_type="soccer")
    assert ar.maxima_for(other)["interview"] == 5  # per league


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "nan"])
def test_a_bad_maximum_is_refused_and_changes_nothing(client, league, bad):
    _host(client, league)
    _save_maxima(client, league, interview=bad)
    assert ar.maxima_for(league)["interview"] == 5


def test_a_reviewer_cannot_change_the_maxima(client, league):
    _as(client, league, "soccer.reviewer")
    assert _save_maxima(client, league, interview="9").status_code == 403


def test_a_lowered_maximum_does_not_block_saving_other_cells(client, league, teams):
    from documents.models import RankingSettings

    AwardScore.objects.create(team=teams[0], criterion="interview", points=5)
    RankingSettings.objects.create(league=league, overall={"interview": "4"})
    data = _form(league, teams, **{"1_interview": "4"})
    data[f"orig_{teams[0].pk}_interview"] = "5"
    data[f"score_{teams[0].pk}_interview"] = "5"
    _as(client, league, "soccer.committee")
    assert client.post(_url(league), data).status_code == 302
    assert AwardScore.objects.get(team=teams[1], criterion="interview").points == 4


def test_a_host_scoring_a_conflicted_team_sees_the_warning_and_the_audit_notes_it(
    client, league, teams
):
    host = _host(client, league)
    teams[0].contacts.create(email=host.email, kind="mentor")
    page = client.get(_url(league)).content.decode()
    assert "disabled" not in page.split(teams[0].name, 1)[1].split("</tr>", 1)[0]
    assert (
        _save(client, league, teams, **{"0_interview": "3", "1_interview": "2"}).status_code == 302
    )
    entries = {
        e.object_pk: e
        for e in LogEntry.objects.get_for_model(AwardScore).filter(action=LogEntry.Action.CREATE)
    }
    conflicted = AwardScore.objects.get(team=teams[0])
    other = AwardScore.objects.get(team=teams[1])
    assert entries[str(conflicted.pk)].additional_data["conflict"]
    assert "conflict" not in entries[str(other.pk)].additional_data
