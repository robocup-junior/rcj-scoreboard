"""The Soccer Ranking page: who may open it, the archive lock, the Overall total in points (the
award total of old) and what the Documents tab changes in it."""

from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import RankingSettings
from documents.ranking import settings_of
from documents.tests.test_scoring import _scored_document
from soccer import award_ranking as ar
from soccer.models import AwardScore

pytestmark = pytest.mark.django_db

TABS = (
    "soccer:ranking_overall",
    "soccer:ranking_matches",
    "soccer:ranking_documents",
    "soccer:ranking_interviews",
)


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")


def _url(league, name="soccer:ranking_overall"):
    return reverse(name, kwargs={"slug": league.tournament.slug})


def _login(client, league, role):
    person = UserFactory()
    if role == "host":
        TournamentMembership.objects.create(user=person, tournament=league.tournament, role="host")
    else:
        StaffGrant.objects.create(user=person, tournament=league.tournament, role=role)
    client.force_login(person)
    return person


@pytest.mark.parametrize("name", TABS)
@pytest.mark.parametrize("role", ["soccer.committee", "host"])
def test_the_committee_and_the_host_open_every_tab(client, league, name, role):
    _login(client, league, role)
    assert client.get(_url(league, name)).status_code == 200


@pytest.mark.parametrize("name", TABS)
@pytest.mark.parametrize(
    "role", ["soccer.reviewer", "soccer.inspector", "soccer.scorekeeper", "rescue.committee"]
)
def test_reviewers_inspectors_and_others_get_403(client, league, name, role):
    _login(client, league, role)
    assert client.get(_url(league, name)).status_code == 403
    assert client.post(_url(league, name), {"action": "save_documents"}).status_code == 403


def test_nothing_is_public(client, league):
    for name in TABS:
        assert client.get(_url(league, name)).status_code != 200


def test_an_archived_tournament_reads_but_refuses_every_save(client, league):
    _login(client, league, "soccer.committee")
    team = TeamFactory(league=league)
    league.tournament.is_archived = True
    league.tournament.archived_at = timezone.now()
    league.tournament.save()
    for name in TABS:
        assert client.get(_url(league, name)).status_code == 200
    posts = (
        ("soccer:ranking_overall", {"action": "save_maxima", "max_interview": "4"}),
        ("soccer:ranking_overall", {"action": "save_scores", f"score_{team.pk}_interview": "1"}),
        ("soccer:ranking_matches", {"action": "save_table1", "top_points": "9", "base": "9"}),
        ("soccer:ranking_documents", {"action": "save_documents", "mode": "sum"}),
    )
    for name, data in posts:
        assert client.post(_url(league, name), {"league": league.pk, **data}).status_code == 423
    assert not AwardScore.objects.exists()
    assert not RankingSettings.objects.exists()
    assert not league.tournament.award_scoring


def test_the_overall_total_is_the_old_award_total_in_the_sum_mode(league, monkeypatch):
    """Gameplay (Table 1) + the counting documents' rubric points + the hand-entered scores."""
    team = TeamFactory(league=league, name="A")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {team.pk: 2})  # Table 1: 27
    _scored_document(league, "Poster", None, {team: 7})  # 0-10 rubric: 7 points
    RankingSettings.objects.create(league=league, documents_mode="sum")
    for criterion, points in (("interview", 3), ("sportsmanship", 2), ("community", 4)):
        AwardScore.objects.create(team=team, criterion=criterion, points=points)
    [row] = ar.award_ranking(league).rows
    assert row.document_points == 7
    assert row.total == 27 + 7 + 3 + 2 + 4


def test_the_weighted_documents_scale_to_the_maximum_of_the_league(league, monkeypatch):
    team = TeamFactory(league=league, name="A")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {team.pk: 1})  # 30
    _scored_document(league, "Poster", None, {team: 5})  # 50% of the rubric
    RankingSettings.objects.create(league=league, overall={"documents": "20"})
    [row] = ar.award_ranking(league).rows
    assert row.document_points == 10
    assert row.total == 40
    # The default maximum is 13.
    settings_of(league).delete()
    assert ar.award_ranking(league).rows[0].document_points == Decimal("6.5")


def test_normalize_to_the_best_team_lifts_a_team_to_the_best_in_the_league(league, monkeypatch):
    best = TeamFactory(league=league, name="Best")
    other = TeamFactory(league=league, name="Other")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {best.pk: 1, other.pk: 2})
    _scored_document(league, "Poster", None, {best: 5, other: 4})
    RankingSettings.objects.create(
        league=league, normalize_to_best=True, overall={"documents": "10"}
    )
    rows = {r.team.name: r for r in ar.award_ranking(league).rows}
    assert rows["Best"].document_points == 10
    assert rows["Other"].document_points == 8


def test_a_team_without_gameplay_place_or_scored_document_is_incomplete(league, monkeypatch):
    team = TeamFactory(league=league, name="A")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {})
    _scored_document(league, "Poster", None, {})
    [row] = ar.award_ranking(league).rows
    assert row.incomplete == ["no gameplay place", "no scored document"]
    assert row.total == 0 and row.team == team


def test_the_incomplete_pill_shows_on_the_overall_tab(client, league):
    _login(client, league, "soccer.committee")
    TeamFactory(league=league, name="Lonely")
    page = client.get(_url(league)).content.decode()
    assert "incomplete" in page and "Lonely" in page


def _overall_row(client, league, team):
    [card] = client.get(_url(league)).context["cards"]
    return next(item for item in card["rows"] if item["row"].team == team)


def test_the_interview_score_is_computed_and_a_hand_entered_score_overrides_it(client, league):
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

    _login(client, league, "soccer.committee")
    team, unscored = TeamFactory(league=league, name="A"), TeamFactory(league=league, name="B")
    interview = InterviewFactory(league=league)
    # 11 of 22 rubric points: half of the default interview maximum of 5.
    person = interviewer_user(league.tournament)
    score_by_title(interview, team, person, {"Design": 6, "Code": 5, "Teamwork": 0})

    item = _overall_row(client, league, team)
    assert item["row"].hand_entered["interview"] == Decimal("2.5")
    assert "computed 2.5" in client.get(_url(league)).content.decode()
    assert "no interview score" in _overall_row(client, league, unscored)["row"].incomplete

    name = f"score_{team.pk}_interview"
    post = {
        "action": "save_scores",
        "league": league.pk,
        name: "4",
        f"orig_{team.pk}_interview": "",
    }
    client.post(_url(league), post)
    row = _overall_row(client, league, team)["row"]
    assert row.hand_entered["interview"] == 4 and row.interview_overridden

    post.update({name: "", f"orig_{team.pk}_interview": "4"})
    client.post(_url(league), post)
    assert _overall_row(client, league, team)["row"].hand_entered["interview"] == Decimal("2.5")


def test_the_interviews_tab_lists_each_teams_result(client, league):
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title

    _login(client, league, "soccer.committee")
    team = TeamFactory(league=league, name="Robo")
    interview = InterviewFactory(league=league)
    person = interviewer_user(league.tournament)
    score_by_title(interview, team, person, {"Design": 6, "Code": 5, "Teamwork": 0})
    page = client.get(_url(league, "soccer:ranking_interviews")).content.decode()
    assert "Robo" in page and "11 <span" in page and "50.00" in page


@pytest.mark.parametrize("role", ["soccer.reviewer", "soccer.interviewer"])
def test_reviewers_and_interviewers_cannot_open_the_interviews_tab(client, league, role):
    _login(client, league, role)
    assert client.get(_url(league, "soccer:ranking_interviews")).status_code == 403


def test_the_documents_tab_switches_the_mode_and_normalizing(client, league):
    _login(client, league, "soccer.committee")
    url = _url(league, "soccer:ranking_documents")
    response = client.post(url, {"action": "save_documents", "league": league.pk, "mode": "sum"})
    assert response.status_code == 302
    assert settings_of(league).documents_mode == "sum"
    response = client.post(
        url,
        {"action": "save_documents", "league": league.pk, "mode": "weighted", "normalize": "on"},
    )
    assert response.status_code == 302
    saved = settings_of(league)
    assert (saved.documents_mode, saved.normalize_to_best) == ("weighted", True)


def test_the_documents_weights_must_add_up_to_100_on_the_page(client, league):
    _login(client, league, "soccer.committee")
    team = TeamFactory(league=league)
    first = _scored_document(league, "First", Decimal(60), {team: 5})
    second = _scored_document(league, "Second", Decimal(40), {team: 5})
    data = {
        "action": "save_documents",
        "league": league.pk,
        "mode": "weighted",
        f"weight_{first.pk}": "70",
        f"weight_{second.pk}": "40",
    }
    response = client.post(
        _url(league, "soccer:ranking_documents"), data, headers={"Accept": "application/json"}
    )
    assert response.status_code == 400
    first.refresh_from_db()
    assert first.ranking_weight == 60
