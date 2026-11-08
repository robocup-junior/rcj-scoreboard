"""Task 8: one hub for every sport, Rescue's document is an ordinary document, per-document
ranking weights."""

import datetime
from decimal import Decimal

import pytest
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory
from documents.models import Document, Review
from documents.review import compute_document_scores
from documents.scoring import league_document_score, weight_problems
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    TeamPortalFactory,
    migrate_documents,
)
from rescue.models import RescueRankingConfig, RescueRun
from rescue.ranking import compute_ranking
from rescue.tests.factories import RescueRunFactory, make_run_stage

pytestmark = pytest.mark.django_db


def _problems(league):
    return weight_problems(Document.objects.filter(league=league))


@pytest.fixture
def rescue(tournament):
    return LeagueFactory(tournament=tournament, abbrev="RSC", league_type="rescue", name="Line")


def _hub(tournament, sport=None):
    url = reverse("documents:hub", kwargs={"slug": tournament.slug})
    return f"{url}?sport={sport}" if sport else url


# ---------------------------------------------------------------------------
# The hub
# ---------------------------------------------------------------------------


def test_rescue_league_card_lists_its_documents_and_add_document(client, host, tournament, rescue):
    DocumentFactory(league=rescue, name="Poster")
    response = client.get(_hub(tournament, "rescue"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "RSC" in html and "Poster" in html and 'value="add_item"' in html

    added = client.post(
        _hub(tournament, "rescue"),
        {"action": "add_item", "league": rescue.pk, "name": "Safety form"},
    )
    new = Document.objects.get(league=rescue, name="Safety form")
    assert added.status_code == 302
    assert added["Location"] == reverse(
        "documents:settings", kwargs={"slug": tournament.slug, "abbrev": "RSC", "pk": new.pk}
    )


AOE = datetime.timezone(datetime.timedelta(hours=-12))  # a date-only deadline is end of day AoE


def test_rescue_league_can_have_two_documents_with_own_deadlines(client, host, tournament, rescue):
    first = DocumentFactory(league=rescue, name="Poster")
    second = DocumentFactory(league=rescue, name="Safety form")
    for config, date in ((first, "2027-03-01"), (second, "2027-04-15")):
        client.post(
            _hub(tournament),
            {"action": "set_deadline", "item": config.pk, "date": date},
        )
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.default_deadline.astimezone(AOE).date() == datetime.date(2027, 3, 1)
    assert second.default_deadline.astimezone(AOE).date() == datetime.date(2027, 4, 15)
    html = client.get(_hub(tournament, "rescue")).content.decode()
    assert "Poster" in html and "Safety form" in html


def test_no_use_standard_items_button(client, host, tournament):
    LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    html = client.get(_hub(tournament, "soccer")).content.decode()
    assert "Use the standard items" not in html
    with pytest.raises(NoReverseMatch):
        reverse("documents:use_standard", kwargs={"slug": tournament.slug})


def test_rescue_document_settings_offer_attach_from_cabinet(client, host, tournament, rescue):
    config = DocumentFactory(league=rescue, name="Poster")
    html = client.get(
        reverse(
            "documents:settings",
            kwargs={"slug": tournament.slug, "abbrev": "RSC", "pk": config.pk},
        )
    ).content.decode()
    picker = reverse(
        "documents:files", kwargs={"slug": tournament.slug, "abbrev": "RSC", "pk": config.pk}
    )
    assert f'data-cabinet-picker-url="{picker}"' in html


def test_old_rescue_portal_link_redirects_to_the_leagues_document(client, tournament, rescue):
    config = DocumentFactory(league=rescue, name="Poster")
    team = TeamFactory(league=rescue)
    token = TeamPortalFactory(team=team).access_token
    old = f"/t/{tournament.slug}/rescue/team/{team.pk}/{token}/document/"
    response = client.get(old)
    assert response.status_code == 308
    assert response["Location"] == reverse(
        "portal:document",
        kwargs={
            "slug": tournament.slug,
            "team_pk": team.pk,
            "token": token,
            "item": config.pk,
        },
    )


# ---------------------------------------------------------------------------
# Weights
# ---------------------------------------------------------------------------


def _scored_document(league, name, weight, scores_by_team, *, counts=True):
    """A counting document with one 0-10 question; ``scores_by_team`` is ``{team: rating}``."""
    config = DocumentFactory(
        league=league,
        name=name,
        counts_toward_ranking=counts,
        ranking_weight=weight,
        requirement="required",
    )
    block = ReviewBlockFactory(league=league, document=config, weight=1)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    reviewer = ReviewerFactory(league=league)
    for team, rating in scores_by_team.items():
        ReviewFactory(
            submission=SubmissionFactory(portal=TeamPortalFactory(team=team), document=config),
            reviewer=reviewer.user,
            scores={str(question.id): rating},
            submitted_at=timezone.now(),
        )
    return config


def test_ranking_weights_two_documents(rescue):
    best, team = TeamFactory(league=rescue, name="Best"), TeamFactory(league=rescue, name="T")
    _scored_document(rescue, "A", Decimal("70"), {best: 10, team: 8})
    _scored_document(rescue, "B", Decimal("30"), {best: 10, team: 6})
    # Normalized against the league's best: 80 and 60; 0.7 * 80 + 0.3 * 60.
    assert league_document_score(rescue)[team.pk] == Decimal(74)
    assert _problems(rescue) == []


def test_a_single_counting_document_weighs_100_by_itself(rescue):
    best, team = TeamFactory(league=rescue, name="Best"), TeamFactory(league=rescue, name="T")
    _scored_document(rescue, "A", None, {best: 10, team: 8})
    assert _problems(rescue) == []
    assert league_document_score(rescue)[team.pk] == Decimal(80)


def test_weights_must_add_up_to_100(client, host, tournament, rescue):
    a = _scored_document(rescue, "A", Decimal("50"), {})
    b = _scored_document(rescue, "B", Decimal("50"), {})
    assert _problems(rescue) == []
    assert "Weights: 100% \u2713" in client.get(_hub(tournament, "rescue")).content.decode()

    response = client.post(
        _hub(tournament, "rescue"),
        {
            "action": "save_weights",
            "league": rescue.pk,
            f"weight_{a.pk}": "60",
            f"weight_{b.pk}": "30",
        },
        follow=True,
    )
    assert "add up to 90%, must be 100%" in response.content.decode()
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.ranking_weight, b.ranking_weight) == (Decimal(50), Decimal(50))

    client.post(
        _hub(tournament, "rescue"),
        {
            "action": "save_weights",
            "league": rescue.pk,
            f"weight_{a.pk}": "60",
            f"weight_{b.pk}": "40",
        },
    )
    a.refresh_from_db()
    assert a.ranking_weight == Decimal(60)


def _post_weights_json(client, tournament, rescue, weights):
    return client.post(
        _hub(tournament, "rescue"),
        {"action": "save_weights", "league": rescue.pk, **weights},
        headers={"Accept": "application/json"},
    )


def test_weights_save_through_the_json_endpoint(client, host, tournament, rescue):
    a = _scored_document(rescue, "A", Decimal("50"), {})
    b = _scored_document(rescue, "B", Decimal("50"), {})

    response = _post_weights_json(
        client, tournament, rescue, {f"weight_{a.pk}": "70", f"weight_{b.pk}": "30"}
    )

    assert response.status_code == 200
    assert response.json() == {"message": "Weights saved", "text": "Weights: 100% \u2713"}
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.ranking_weight, b.ranking_weight) == (Decimal(70), Decimal(30))


def test_weights_that_do_not_add_up_are_refused_by_the_json_endpoint(
    client, host, tournament, rescue
):
    a = _scored_document(rescue, "A", Decimal("50"), {})
    b = _scored_document(rescue, "B", Decimal("50"), {})

    response = _post_weights_json(
        client, tournament, rescue, {f"weight_{a.pk}": "60", f"weight_{b.pk}": "30"}
    )

    assert response.status_code == 400
    assert response.json() == {"error": "Weights add up to 90%, must be 100%."}
    a.refresh_from_db()
    assert a.ranking_weight == Decimal(50)


def test_a_weight_set_that_does_not_add_up_is_reported(rescue):
    _scored_document(rescue, "A", Decimal("50"), {})
    _scored_document(rescue, "B", Decimal("37"), {})
    assert _problems(rescue) == ["Weights add up to 87%, must be 100%."]


def _rescue_stage_with_two_teams(league):
    stage = make_run_stage(league=league)
    team_a = TeamFactory(league=league, name="A")
    team_b = TeamFactory(league=league, name="B")
    played = RescueRun.Status.SCORED
    RescueRunFactory(stage=stage, team=team_a, score=100, normalization_group="G", status=played)
    RescueRunFactory(stage=stage, team=team_b, score=50, normalization_group="G", status=played)
    return stage, team_a, team_b


def test_ranking_with_one_counting_document_matches_old_value(rescue):
    stage, team_a, team_b = _rescue_stage_with_two_teams(rescue)
    # The document score is 0.8 for A (rated 8 of the league's best 10): 80%.
    config = _scored_document(
        rescue, "Document Submission", Decimal("100"), {team_a: 8, team_b: 10}
    )
    old_document_score = compute_document_scores(config)[team_a.pk]["score"]
    assert old_document_score == Decimal("0.8")

    mode = RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT
    rows, _mode, _n = compute_ranking(stage, config=RescueRankingConfig(mode=mode, best_n=5))
    row_a = next(r for r in rows if r.team == team_a)
    # Before the change: 0.8 * normalized game (1.0) + 0.2 * the document's own score.
    assert row_a.final_score == Decimal("0.8") * Decimal(1) + Decimal("0.2") * old_document_score
    assert Review.objects.filter(submission__document=config).count() == 2


# ---------------------------------------------------------------------------
# Migration 0005: documents are items, weights from points
# ---------------------------------------------------------------------------

BEFORE = [("documents", "0004_portal_for_every_team")]


@pytest.fixture
def at_before():
    apps = migrate_documents(BEFORE)
    yield apps
    migrate_documents()


def _old_rows(apps):
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    tournament = Tournament.objects.create(
        name="T", slug="t-weights", start_date="2026-01-01", end_date="2026-01-02"
    )
    rescue = League.objects.create(
        tournament=tournament, name="Line", abbrev="LN", league_type="rescue", order=0
    )
    other = League.objects.create(
        tournament=tournament, name="Maze", abbrev="MZ", league_type="rescue", order=1
    )
    soccer = League.objects.create(
        tournament=tournament, name="Open", abbrev="SO", league_type="soccer", order=2
    )
    return tournament, rescue, other, soccer


@pytest.mark.django_db(transaction=True)
def test_migrated_enabled_rescue_document_is_required_and_counts(at_before):
    apps = at_before
    Document = apps.get_model("documents", "Document")
    tournament, rescue, _other, _soccer = _old_rows(apps)
    Document.objects.create(
        tournament=tournament, league=rescue, kind="document", name="", enabled=True
    )

    apps = migrate_documents()
    row = apps.get_model("documents", "Document").objects.get(league_id=rescue.pk)
    assert row.requirement == "required"
    assert row.counts_toward_ranking and row.ranking_weight == Decimal("100.00")
    assert row.name == "Document Submission"
    assert not hasattr(row, "kind")


@pytest.mark.django_db(transaction=True)
def test_migrated_disabled_rescue_document_is_off(at_before):
    apps = at_before
    Document = apps.get_model("documents", "Document")
    tournament, _rescue, other, _soccer = _old_rows(apps)
    Document.objects.create(
        tournament=tournament, league=other, kind="document", name="Mine", enabled=False
    )

    apps = migrate_documents()
    row = apps.get_model("documents", "Document").objects.get(league_id=other.pk)
    assert row.requirement == "off" and row.name == "Mine"


@pytest.mark.django_db(transaction=True)
def test_soccer_award_totals_unchanged_after_weight_migration(at_before):
    apps = at_before
    Document = apps.get_model("documents", "Document")
    tournament, _rescue, _other, soccer = _old_rows(apps)
    for key, points in (("tdp", 7), ("poster", 5), ("video", 1)):
        Document.objects.create(
            tournament=tournament,
            league=soccer,
            kind="item",
            name=key,
            template_key=key,
            enabled=True,
            requirement="required",
            counts_toward_ranking=True,
            ranking_points=Decimal(points),
            score_mode="absolute",
            scoring={"max_points": points},
            order=points,
        )

    migrate_documents()
    from core.models import League
    from documents.models import Document
    from soccer.award_ranking import award_ranking

    league = League.objects.get(pk=soccer.pk)
    configs = list(Document.objects.filter(league=league).order_by("order"))
    assert [c.ranking_weight for c in configs] == [
        Decimal("7.69"),
        Decimal("38.46"),
        Decimal("53.85"),
    ]
    assert _problems(league) == []
    # Ratings 3 of 6 for the TDP and 6 of 6 for the others: the points are the sum, 15.
    team = TeamFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    for config, rating in zip(configs, (6, 6, 3), strict=True):
        block = ReviewBlockFactory(league=league, document=config)
        question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=6)
        ReviewFactory(
            submission=SubmissionFactory(portal=TeamPortalFactory(team=team), document=config),
            reviewer=reviewer.user,
            scores={str(question.id): rating},
            submitted_at=timezone.now(),
        )
    old_total = sum(compute_document_scores(c)[team.pk]["score"] for c in configs)
    assert old_total == Decimal("15.00")
    (row,) = award_ranking(league).rows
    # The award ranking weighs the share of each maximum, so its total is what it always was.
    assert row.documents == Decimal("9.50")
    assert row.total == Decimal("9.50")


@pytest.mark.django_db(transaction=True)
def test_migration_drops_the_stored_maximum(at_before):
    apps = at_before
    Document = apps.get_model("documents", "Document")
    tournament, _rescue, _other, soccer = _old_rows(apps)
    kw = dict(
        tournament=tournament, league=soccer, kind="item", enabled=True, requirement="required",
        counts_toward_ranking=True, score_mode="absolute",
    )  # fmt: skip
    bare = Document.objects.create(
        name="bare", ranking_points=Decimal(7), scoring={}, order=0, **kw
    )
    set_ = Document.objects.create(
        name="set", ranking_points=Decimal(5), scoring={"max_points": 9}, order=1, **kw
    )
    migrate_documents()
    from documents.models import Document as Real

    # The stored maximum is gone (0014): the maximum is the rubric's sum, derived on every read.
    for pk in (bare.pk, set_.pk):
        assert "max_points" not in Real.objects.get(pk=pk).scoring
