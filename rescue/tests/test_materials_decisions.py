"""Decision page 5 (2026-11-05): V4-6 maximum is the source, V4-15 flagged conflicted reviews,
V4-16 unscored submissions."""

import json
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, DocumentReviewer, TeamDocument
from rescue.materials import ensure_material, ensure_soccer_materials
from rescue.portal import get_or_create_team_profile
from rescue.review import DocumentReview, compute_material_scores, material_max_points
from rescue.tests.factories import item_pk
from soccer import award_ranking as ar

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _config_url(league, kind):
    return reverse(
        "materials:config",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, kind),
        },
    )


def _post_data(config, **over):
    data = {
        "requirement": config.requirement,
        "hand_in": config.hand_in,
        "formats": ", ".join(config.file_formats),
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "scoring_max_points": "5",
        "scoring_bonus_points": "0",
    }
    data.update(over)
    return data


def test_v4_6_the_maximum_is_the_source_of_the_ranking_weight(client, host, league):
    config, _ = ensure_material(league, "poster")
    assert material_max_points(config) == Decimal(5)
    data = _post_data(config, scoring_max_points="8", counts_toward_ranking="on")
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert config.ranking_points == Decimal(8)
    assert material_max_points(config) == Decimal(8)
    # The old, separate input is gone from the page.
    assert 'name="ranking_points"' not in client.get(_config_url(league, "poster")).content.decode()


def test_v4_6_the_bonus_cannot_exceed_the_maximum(client, host, league):
    config, _ = ensure_material(league, "poster")
    data = _post_data(config, scoring_max_points="3", scoring_bonus_points="4")
    response = client.post(_config_url(league, "poster"), data)
    assert response.status_code == 400
    assert "be higher than it" in response.content.decode()
    config.refresh_from_db()
    assert config.scoring["max_points"] == 5


def test_v4_16_the_journal_defaults_to_unscored_and_shows_no_number(league):
    ensure_soccer_materials(league)
    journal = DocumentConfig.objects.get(league=league, template_key="journal")
    poster = DocumentConfig.objects.get(league=league, template_key="poster")
    assert journal.is_unscored and not poster.is_unscored
    team = TeamFactory(league=league)
    document = TeamDocument.objects.create(profile=get_or_create_team_profile(team), config=journal)
    reviewer = UserFactory()
    DocumentReviewer.objects.create(user=reviewer, league=league)
    ranking = ar.award_ranking(league)
    assert [c.template_key for c in ranking.unscored_columns] == ["journal"]
    assert ranking.rows[0].unscored == {journal.pk: False}
    DocumentReview.objects.create(
        document=document, reviewer=reviewer, scores={}, submitted_at=timezone.now()
    )
    ranking = ar.award_ranking(league)
    row = ranking.rows[0]
    assert row.unscored == {journal.pk: True}
    assert journal.pk not in row.materials and journal.pk not in row.review_only
    assert row.total == 0


def test_v4_16_any_material_can_be_made_unscored(client, host, league):
    config, _ = ensure_material(league, "poster")
    data = _post_data(config, unscored="on", counts_toward_ranking="on")
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert config.is_unscored and not config.counts_toward_ranking
    assert [c.template_key for c in ar.award_ranking(league).unscored_columns] == ["poster"]
    # And back: a scored material again.
    data = _post_data(config, counts_toward_ranking="on")
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert not config.is_unscored and config.counts_toward_ranking


def test_v4_16_the_award_ranking_page_says_reviewed_without_a_number(client, host, league):
    ensure_soccer_materials(league)
    TeamFactory(league=league)
    page = client.get(
        reverse("soccer:award_ranking", kwargs={"slug": league.tournament.slug, "abbrev": "SOC"})
    ).content.decode()
    assert "(unscored)" in page and "Not reviewed" in page


def test_v4_15_a_review_by_a_later_conflicted_reviewer_still_counts_but_is_flagged(
    client, host, tournament, league
):
    config, _ = ensure_material(league, "poster")
    team = TeamFactory(league=league, name="Alpha")
    document = TeamDocument.objects.create(profile=get_or_create_team_profile(team), config=config)
    reviewer = UserFactory(email="rev@example.org")
    DocumentReviewer.objects.create(user=reviewer, league=league)
    questions = [q for b in config.review_blocks.all() for q in b.questions.all()]
    DocumentReview.objects.create(
        document=document,
        reviewer=reviewer,
        scores={str(q.id): 5 for q in questions},
        submitted_at=timezone.now(),
    )
    status = reverse(
        "materials:review_status",
        kwargs={"slug": tournament.slug, "abbrev": "SOC", "item": item_pk(team.league, "poster")},
    )
    assert "conflict of interest" not in client.get(status).content.decode()
    team.contacts.create(email=reviewer.email, kind="mentor")  # the conflict arrives later
    page = client.get(status).content.decode()
    assert "Reviews with a conflict of interest" in page
    assert "rev@example.org" in page and "Alpha" in page
    assert compute_material_scores(config)[team.pk]["score"] == Decimal("5.00")


def test_n81_saving_a_material_in_the_hand_in_step_returns_to_the_materials_list(
    client, host, league
):
    from core import wizard

    config, _ = ensure_material(league, "poster")
    data = _post_data(config)
    url = _config_url(league, "poster")
    # Outside the wizard a save stays on the page.
    assert client.post(url, data).url == url
    wizard.enable(league.tournament)
    wizard.go(league.tournament, wizard.Position("handin"))
    response = client.post(url, data)
    assert response.status_code == 302
    assert response.url == reverse("materials:hub", kwargs={"slug": league.tournament.slug})
