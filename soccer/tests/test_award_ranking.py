"""#402 PR7: absolute material scores and the plain-sum award ranking."""

from decimal import Decimal

import pytest
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from soccer import award_ranking as ar
from soccer.models import AwardScore

pytestmark = pytest.mark.django_db


@pytest.fixture
def league():
    return LeagueFactory(tournament=TournamentFactory(), abbrev="SOC", league_type="soccer")


def test_table_1_points():
    scoring = ar.scoring_for(TournamentFactory())
    points = [ar.gameplay_points(p, scoring) for p in (1, 2, 3, 4, 19, 28, 40, None)]
    assert points == [30, 27, 25, 24, 9, 0, 0, 0]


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


def test_the_total_adds_the_documents_that_count_and_lists_the_others(league, monkeypatch):
    from django.utils import timezone

    from documents.tests.factories import (
        DocumentFactory,
        ReviewAssignmentFactory,
        ReviewBlockFactory,
        ReviewerFactory,
        ReviewFactory,
        ReviewQuestionFactory,
        SubmissionFactory,
    )

    team = TeamFactory(league=league, name="A")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {team.pk: 28})  # no gameplay points
    row = ReviewerFactory(league=league)
    reviewer = row.user
    scored = {}
    for name, counts, unscored in (
        ("TDP", True, False),
        ("Journal", False, False),
        ("Vote", False, True),
    ):
        document = DocumentFactory(
            league=league,
            name=name,
            requirement="required",
            counts_toward_ranking=counts,
            score_mode="absolute",
            scoring={"unscored": unscored},
        )
        block = ReviewBlockFactory(document=document)
        ReviewAssignmentFactory(review_block=block, reviewer=row)
        question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=7)
        ReviewFactory(
            submission=SubmissionFactory(team=team, document=document, submitted_at=timezone.now()),
            reviewer=reviewer,
            scores={str(question.id): 7},
            submitted_at=timezone.now(),
        )
        scored[name] = document

    ranking = ar.award_ranking(league)
    [row] = ranking.rows
    assert row.documents == {scored["TDP"].pk: Decimal("7.00")}
    assert row.review_only == {scored["Journal"].pk: Decimal("7.00")}
    assert row.unscored == {scored["Vote"].pk: True}
    assert row.total == 7


def _scored_document(league, name="Poster", **fields):
    from documents.tests.factories import DocumentFactory, ReviewBlockFactory, ReviewQuestionFactory

    document = DocumentFactory(
        league=league,
        name=name,
        requirement="required",
        counts_toward_ranking=True,
        score_mode="absolute",
        **fields,
    )
    question = ReviewQuestionFactory(
        review_block=ReviewBlockFactory(document=document),
        scale_least=0,
        scale_most=5,
    )
    return document, question


def _review(team, document, question, level, *, reviewer, submitted=True, penalty=0):
    from django.utils import timezone

    from documents.models import Reviewer, Submission
    from documents.tests.factories import (
        ReviewAssignmentFactory,
        ReviewFactory,
        SubmissionFactory,
    )

    row = Reviewer.objects.get(user=reviewer, league=document.league)
    if not row.block_assignments.filter(review_block=question.review_block).exists():
        ReviewAssignmentFactory(review_block=question.review_block, reviewer=row)

    submission = Submission.objects.filter(team=team, document=document).first() or (
        SubmissionFactory(
            team=team, document=document, penalty_percent=penalty, submitted_at=timezone.now()
        )
    )
    return ReviewFactory(
        submission=submission,
        reviewer=reviewer,
        scores={str(question.id): level},
        submitted_at=timezone.now() if submitted else None,
    )


def test_the_total_is_a_plain_sum_with_the_hand_entered_scores(league, monkeypatch):
    from documents.tests.factories import ReviewerFactory

    team = TeamFactory(league=league, name="A")
    rival = TeamFactory(league=league, name="B")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {team.pk: 19, rival.pk: 5})
    document, question = _scored_document(league)
    _review(team, document, question, 5, reviewer=ReviewerFactory(league=league).user)
    for criterion, points in (("interview", 3), ("sportsmanship", 2), ("community", 5)):
        AwardScore.objects.create(team=team, criterion=criterion, points=points)
    ranking = ar.award_ranking(league)
    by_name = {row.team.name: row for row in ranking.rows}
    assert by_name["A"].total == 9 + 5 + 3 + 2 + 5
    assert by_name["B"].total == 23  # place 5: 28 - 5
    assert [row.team.name for row in ranking.rows] == ["A", "B"]


def test_the_total_multiplies_each_document_by_its_weight_and_shows_normalized_as_percent(
    league, monkeypatch
):
    from documents.tests.factories import ReviewerFactory

    team = TeamFactory(league=league, name="A")
    monkeypatch.setattr(ar, "gameplay_places", lambda lg: {team.pk: 28})
    document, question = _scored_document(league, ranking_weight=Decimal(50))
    unweighted, other_question = _scored_document(league, name="Journal")
    reviewer = ReviewerFactory(league=league).user
    _review(team, document, question, 4, reviewer=reviewer)
    _review(team, unweighted, other_question, 2, reviewer=reviewer)
    [row] = ar.award_ranking(league).rows
    assert row.documents == {document.pk: Decimal("4.00"), unweighted.pk: Decimal("2.00")}
    assert row.total == Decimal("4.00")  # 4 x 50% + 2 x 100%
    document.score_mode = "normalized"
    document.save()
    [row] = ar.award_ranking(league).rows
    [(config, shown, is_percent), _second] = row.cells
    assert (config.pk, shown, is_percent) == (document.pk, Decimal(100), True)  # best team: 1.0
    assert row.total == Decimal("2.50")  # 1 x 50% + 2


@pytest.fixture
def host(client, league):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=league.tournament, role="host")
    client.force_login(user)
    return user


def _settings_url(league):
    return reverse(
        "soccer:award_ranking_settings",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _ranking_url(league):
    return reverse(
        "soccer:award_ranking", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


@pytest.mark.parametrize(
    "post",
    [
        {"top_points": "NaN", "base": "10"},
        {"top_points": "10, Infinity", "base": "10"},
        {"top_points": "10", "base": "NaN"},
        {"top_points": "10", "base": "Infinity"},
        {"top_points": "10", "base": "1e999"},
        {"top_points": "5000", "base": "10"},
    ],
)
def test_non_finite_or_huge_ranking_points_are_refused(client, host, league, post):
    before = dict(league.tournament.award_scoring or {})
    response = client.post(_settings_url(league), post)
    assert response.status_code == 302
    league.tournament.refresh_from_db()
    assert (league.tournament.award_scoring or {}) == before


@pytest.mark.parametrize("criterion", ["interview", "sportsmanship", "community"])
@pytest.mark.parametrize("maximum", ["1000", "1000.01", "5000"])
def test_criterion_maximum_obeys_the_same_point_limit(client, host, league, criterion, maximum):
    before = dict(league.tournament.award_scoring or {})
    response = client.post(
        _settings_url(league),
        {"top_points": "10", "base": "10", f"max_{criterion}": maximum},
    )
    assert response.status_code == 302
    league.tournament.refresh_from_db()
    if maximum == "1000":
        assert league.tournament.award_scoring["maxima"][criterion] == 1000
    else:
        assert (league.tournament.award_scoring or {}) == before


def test_a_late_archive_refuses_the_ranking_settings(client, host, league, monkeypatch):
    from core.archive import TournamentArchived

    def refuse(*args, **kwargs):
        raise TournamentArchived(league.tournament)

    monkeypatch.setattr("core.archive.lock_tournament", refuse)
    response = client.post(_settings_url(league), {"top_points": "10, 8", "base": "20"})
    assert response.status_code == 423
    league.tournament.refresh_from_db()
    assert not league.tournament.award_scoring


def test_an_undisclosed_ranking_is_refused_before_it_is_computed(client, league, monkeypatch):
    league.tournament.is_public = True
    league.tournament.save()

    def boom(*args, **kwargs):
        raise AssertionError("the ranking was computed for a 404")

    monkeypatch.setattr("soccer.views.award_ranking.award_ranking", boom)
    assert client.get(_ranking_url(league)).status_code == 404


def test_the_empty_ranking_row_spans_every_column(client, host, league):
    import re

    html = client.get(_ranking_url(league)).content.decode()
    head = html.split("<thead>")[1].split("</thead>")[0]
    columns = len(re.findall(r"<th\b", head))
    assert f'colspan="{columns}"' in html
