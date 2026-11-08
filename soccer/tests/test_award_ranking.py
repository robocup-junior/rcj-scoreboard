"""#402 PR7: absolute material scores and the plain-sum award ranking."""

from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import Review, Reviewer, Submission
from documents.review import compute_document_scores
from documents.tests.factories import SITE_TYPE_NAMES, seed_standard
from soccer import award_ranking as ar
from soccer.models import AwardScore

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    league = LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")
    seed_standard(league)
    return league


def _pk(league, key):
    from documents.tests.factories import item_pk

    return item_pk(league, key)


def _review(league, team, kind, levels, *, reviewer=None, submitted=True):
    """A review of ``team``'s ``kind`` giving each question the level in ``levels`` (by order)."""
    from documents.models import Document

    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES[kind])
    reviewer = reviewer or UserFactory()
    Reviewer.objects.get_or_create(user=reviewer, league=league)
    document, _ = Submission.objects.get_or_create(portal=team.portal, document=config)
    questions = [q for b in config.review_blocks.all() for q in b.questions.all()]
    scores = {str(q.id): levels[i] for i, q in enumerate(questions)}
    return Review.objects.create(
        submission=document,
        reviewer=reviewer,
        scores=scores,
        submitted_at=timezone.now() if submitted else None,
    )


def _score(league, team, kind):
    from documents.models import Document

    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES[kind])
    return compute_document_scores(config)[team.pk]["score"]


def test_table_1_points():
    scoring = ar.scoring_for(TournamentFactory())
    points = [ar.gameplay_points(p, scoring) for p in (1, 2, 3, 4, 19, 28, 40, None)]
    assert points == [30, 27, 25, 24, 9, 0, 0, 0]


def test_absolute_scores_follow_the_published_maxima(league):
    team = TeamFactory(league=league)
    # TDP: four items at the top level (5) and two items worth 1: the maximum is the sum, 22.
    _review(league, team, "tdp", [5, 5, 5, 5, 1, 1])
    assert _score(league, team, "tdp") == Decimal("22.00")
    # Half marks: the points are the sum of the levels picked.
    other = TeamFactory(league=league)
    _review(league, other, "tdp", [3, 3, 3, 3, 1, 0])
    assert _score(league, other, "tdp") == Decimal("13.00")
    # Poster: six items at the top level give 30; video: one yes gives 1.
    _review(league, team, "poster", [5] * 6)
    _review(league, team, "video", [1])
    assert _score(league, team, "poster") == Decimal("30.00")
    assert _score(league, team, "video") == Decimal("1.00")


def test_drafts_and_strangers_do_not_count_and_scores_average(league):
    team = TeamFactory(league=league)
    _review(league, team, "poster", [5] * 6, submitted=False)
    assert _score(league, team, "poster") == 0
    _review(league, team, "poster", [5] * 6)
    _review(league, team, "poster", [1] * 6)
    assert _score(league, team, "poster") == Decimal("18.00")  # the average level is 3 of 5
    document = Submission.objects.get(
        portal__team=team, document__type__name=SITE_TYPE_NAMES["poster"]
    )
    document.penalty_percent = 20
    document.save()
    assert _score(league, team, "poster") == Decimal("14.40")


def test_the_total_is_a_plain_sum_and_review_only_is_not_added(league, monkeypatch):
    team = TeamFactory(league=league, name="A")
    rival = TeamFactory(league=league, name="B")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {team.pk: 19, rival.pk: 1})
    _review(league, team, "tdp", [5, 5, 5, 5, 1, 1])  # 22
    _review(league, team, "poster", [5] * 6)  # 30
    _review(league, team, "video", [1])  # 1
    _review(league, team, "journal", [5, 5, 5])  # review only: not added
    for criterion, points in (("interview", 3), ("sportsmanship", 2), ("community", 5)):
        AwardScore.objects.create(team=team, criterion=criterion, points=points)
    ranking = ar.award_ranking(league)
    by_name = {row.team.name: row for row in ranking.rows}
    # 9 (place 19) + 13 for documents at 100% + 3 + 2 + 5: the weights, not the raw points, count.
    assert by_name["A"].total == 32
    assert by_name["A"].unscored == {_pk(league, "journal"): True}  # reviewed, no number (V4-16)
    assert _pk(league, "journal") not in by_name["A"].materials and not by_name["A"].review_only
    assert by_name["B"].total == 30  # the winner of the gameplay only
    assert [row.team.name for row in ranking.rows] == ["A", "B"]
    assert [row.rank for row in ranking.rows] == [1, 2]


def test_a_tie_goes_to_the_better_gameplay_place(league, monkeypatch):
    first = TeamFactory(league=league, name="First")
    second = TeamFactory(league=league, name="Second")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {first.pk: 1, second.pk: 2})
    AwardScore.objects.create(team=second, criterion="interview", points=3)  # 27 + 3 = 30
    ranking = ar.award_ranking(league)
    assert [r.total for r in ranking.rows] == [30, 30]
    assert [r.team.name for r in ranking.rows] == ["First", "Second"]
    assert [r.rank for r in ranking.rows] == [1, 2]


def test_the_conversion_is_configurable_per_tournament(league):
    league.tournament.award_scoring = {"top_points": [10, 5], "base": 20}
    scoring = ar.scoring_for(league.tournament)
    assert [ar.gameplay_points(p, scoring) for p in (1, 2, 3, 10)] == [10, 5, 17, 10]


def test_gameplay_places_come_from_the_last_complete_stage_derived_from_results(league):
    """Completion is derived from the matches, never from ``Stage.status``."""
    from core.tests.factories import StageEntryFactory, StageFactory
    from soccer.tests.factories import MatchFactory, report_match

    assert ar.gameplay_places(league) == {}
    StageFactory(league=league)  # no matches: not complete
    assert ar.gameplay_places(league) == {}

    stage = StageFactory(league=league, order=5)
    teams = TeamFactory.create_batch(2, league=league)
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    played = MatchFactory(stage=stage, home_team=teams[0], away_team=teams[1])
    assert ar.gameplay_places(league) == {}  # a scheduled match is still to play
    # The stored status is ignored in both directions.
    assert stage.status == "draft"
    report_match(played, 2, 0)
    assert ar.gameplay_places(league) == {teams[0].pk: 1, teams[1].pk: 2}

    # A later stage with an unplayed match is not finished: the places stay with stage 5.
    later = StageFactory(league=league, order=9)
    MatchFactory(stage=later)
    assert ar.gameplay_places(league) == {teams[0].pk: 1, teams[1].pk: 2}


def test_the_page_is_hidden_until_disclosed(client, league):
    url = reverse("soccer:award_ranking", kwargs={"slug": league.tournament.slug, "abbrev": "SOC"})
    league.tournament.is_public = True
    league.tournament.save()
    assert client.get(url).status_code == 404
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    client.force_login(host)
    assert client.get(url).status_code == 200
    settings_url = reverse(
        "soccer:award_ranking_settings",
        kwargs={"slug": league.tournament.slug, "abbrev": "SOC"},
    )
    response = client.post(settings_url, {"top_points": "10, 8", "base": "20", "disclosed": "on"})
    assert response.status_code == 302
    league.tournament.refresh_from_db()
    # Saving points never publishes (D-V4-14): publishing is its own action.
    assert league.tournament.award_scoring == {
        "top_points": [10.0, 8.0],
        "base": 20.0,
        "disclosed": False,
        "maxima": {"interview": 5.0, "sportsmanship": 3.0, "community": 5.0},
        "documents_points": {},
    }
    client.logout()
    assert client.get(url).status_code == 404
    client.force_login(host)
    publish_url = reverse(
        "soccer:award_ranking_publish", kwargs={"slug": league.tournament.slug, "abbrev": "SOC"}
    )
    assert client.post(publish_url, {"action": "publish"}).status_code == 302
    league.tournament.refresh_from_db()
    assert league.tournament.award_scoring["disclosed"] is True
    client.logout()
    assert client.get(url).status_code == 200


def test_settings_need_the_documents_capability(client, league):
    person = UserFactory()
    StaffGrant.objects.create(user=person, tournament=league.tournament, role="soccer.reviewer")
    client.force_login(person)
    url = reverse(
        "soccer:award_ranking_settings", kwargs={"slug": league.tournament.slug, "abbrev": "SOC"}
    )
    assert client.post(url, {"base": "5"}).status_code == 403


def test_documents_points_setting_feeds_the_shown_total(client, league):
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    client.force_login(host)
    team = TeamFactory(league=league)
    _review(league, team, "poster", [5] * 6)
    kw = {"slug": league.tournament.slug, "abbrev": "SOC"}
    client.post(
        reverse("soccer:award_ranking_settings", kwargs=kw),
        {"top_points": "10", "base": "20", "documents_points": "20"},
    )
    row = ar.award_ranking(league).rows[0]
    assert row.documents > 0
    assert row.total == row.gameplay + row.documents + sum(row.hand_entered.values())
    page = client.get(reverse("soccer:award_ranking", kwargs=kw)).content.decode()
    assert '<th scope="col">Documents</th>' in page
    assert f"{row.documents.normalize():f}" in page


def test_query_count_is_fixed_per_league(league):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def count():
        with CaptureQueriesContext(connection) as ctx:
            ar.award_ranking(league)
        return len(ctx)

    TeamFactory.create_batch(2, league=league)
    few = count()
    TeamFactory.create_batch(20, league=league)
    assert count() == few


def test_organizer_override_needs_a_reason_shows_and_resets(client, league):
    from auditlog.models import LogEntry

    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=league.tournament, role="host")
    client.force_login(host)
    team = TeamFactory(league=league)
    kw = {"slug": league.tournament.slug, "abbrev": "SOC"}
    url = reverse("soccer:award_ranking_override", kwargs=kw)
    client.post(url, {"team": team.pk, "total": "42", "reason": "", "action": "set"})
    league.tournament.refresh_from_db()
    assert "overrides" not in league.tournament.award_scoring  # a reason is required
    client.post(url, {"team": team.pk, "total": "42", "reason": "Jury recount", "action": "set"})
    page = client.get(reverse("soccer:award_ranking", kwargs=kw)).content.decode()
    assert "overridden" in page and "Jury recount" in page and "42" in page
    assert ar.award_ranking(league).rows[0].computed_total is not None
    assert any(
        "Jury recount" in (entry.additional_data or {}).get("override", "")
        for entry in LogEntry.objects.all()
    )
    # saving the points keeps it
    client.post(
        reverse("soccer:award_ranking_settings", kwargs=kw), {"top_points": "10", "base": "20"}
    )
    league.tournament.refresh_from_db()
    assert str(team.pk) in league.tournament.award_scoring["overrides"]
    client.post(url, {"team": team.pk, "action": "reset"})
    league.tournament.refresh_from_db()
    assert league.tournament.award_scoring["overrides"] == {}


def test_a_final_without_the_tick_after_semis_gives_places_one_to_four(league):
    """1, 2 from the final; 3, 4 from the semi-finals ranking (the losers in seed order)."""
    from core.tests.factories import StageFactory
    from soccer.fixtures import generate_single_elim
    from soccer.models import STAGE_TYPE_SINGLE_ELIM
    from soccer.services.auto_seed import auto_seed_from_source
    from soccer.tests.factories import SoccerStageConfigFactory, make_soccer_stage, report_match

    semis, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=4,
        league=league,
        se_bracket_size=4,
        knockout_format="single_round",
        third_place_match=False,
    )
    seeds = {e.team_id: e.seed for e in entries}
    generate_single_elim(semis)
    for match in semis.matches.all():
        report_match(match, 1, 0)  # the home side (the better seed) wins
    final = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=semis.order + 1)
    SoccerStageConfigFactory(
        stage=final,
        se_bracket_size=2,
        third_place_match=False,
        seed_source_stage=semis,
        takes_from_place=1,
        takes_to_place=2,
    )
    auto_seed_from_source(final)
    generate_single_elim(final)
    report_match(final.matches.get(), 1, 0)
    places = ar.gameplay_places(league)
    assert sorted((p, seeds[t]) for t, p in places.items()) == [(1, 1), (2, 2), (3, 3), (4, 4)]
