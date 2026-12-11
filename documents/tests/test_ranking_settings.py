"""How a league's documents count in its ranking: Weighted or Sum of points, normalize to the
best team, the weights that must add up to 100, and the incomplete flag."""

from decimal import Decimal

import pytest

from core.tests.factories import TeamFactory
from documents.models import RankingSettings
from documents.ranking import documents_part, save_documents_settings, settings_of
from documents.tests.scoring_helpers import _scored_document

pytestmark = pytest.mark.django_db


@pytest.fixture
def two_documents(league):
    """Team ``a`` is the league's best in both (5 and 10), ``b`` has 4 and 6, ``c`` none."""
    a, b, c = (TeamFactory(league=league, name=n) for n in "abc")
    first = _scored_document(league, "First", Decimal(60), {a: 5, b: 4})
    second = _scored_document(league, "Second", Decimal(40), {a: 10, b: 6})
    return (a, b, c), (first, second)


def _post(first, second, **fields):
    return {
        f"weight_{first.pk}": "60",
        f"weight_{second.pk}": "40",
        "mode": "weighted",
        **fields,
    }


def test_weighted_counts_each_document_as_a_share_of_its_maximum(league, two_documents):
    (a, b, _c), _documents = two_documents
    part = documents_part(league)
    # a: 0.6 * 50 + 0.4 * 100; b: 0.6 * 40 + 0.4 * 60.
    assert part.teams[a.pk].value == Decimal(70)
    assert part.teams[b.pk].value == Decimal(48)


def test_sum_of_points_adds_the_rubric_points_up_without_weights(league, two_documents):
    (a, b, _c), _documents = two_documents
    RankingSettings.objects.create(league=league, documents_mode=RankingSettings.DocumentsMode.SUM)
    part = documents_part(league)
    assert part.teams[a.pk].value == Decimal(15)
    assert part.teams[b.pk].value == Decimal(10)
    assert part.problems == []


def test_normalize_to_the_best_team_scales_each_document_to_the_league_best(league, two_documents):
    (a, b, _c), _documents = two_documents
    RankingSettings.objects.create(league=league, normalize_to_best=True)
    part = documents_part(league)
    # First: best is 5, so a 100% and b 80%; Second: best is 10, so 100% and 60%.
    assert part.teams[a.pk].value == Decimal(100)
    assert part.teams[b.pk].value == Decimal(72)


def test_a_team_without_a_scored_document_gets_zero_and_is_incomplete(league, two_documents):
    (a, _b, c), _documents = two_documents
    part = documents_part(league)
    assert part.teams[c.pk].value == Decimal(0)
    assert part.teams[c.pk].scored is False
    assert part.teams[a.pk].scored is True


def test_weights_that_do_not_add_up_to_100_are_refused_and_nothing_is_saved(league, two_documents):
    _teams, (first, second) = two_documents
    post = _post(first, second, **{f"weight_{second.pk}": "30", "normalize": "on"})
    error = save_documents_settings(league, post)
    assert error is not None and "100" in error
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.ranking_weight, second.ranking_weight) == (Decimal(60), Decimal(40))
    assert settings_of(league).normalize_to_best is False


def test_weights_that_add_up_are_saved_with_the_switches(league, two_documents):
    (a, _b, _c), (first, second) = two_documents
    post = _post(
        first, second, normalize="on", **{f"weight_{first.pk}": "25", f"weight_{second.pk}": "75"}
    )
    assert save_documents_settings(league, post) is None
    first.refresh_from_db()
    assert first.ranking_weight == Decimal(25)
    assert settings_of(league).normalize_to_best is True
    assert documents_part(league).teams[a.pk].value == Decimal(100)


def test_the_sum_mode_needs_no_weights(league, two_documents):
    _teams, _documents = two_documents
    assert save_documents_settings(league, {"mode": "sum"}) is None
    assert settings_of(league).documents_mode == RankingSettings.DocumentsMode.SUM


def test_an_unknown_mode_is_refused(league, two_documents):
    assert save_documents_settings(league, {"mode": "median"}) is not None
