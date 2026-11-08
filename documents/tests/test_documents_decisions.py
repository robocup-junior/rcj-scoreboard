"""Decision page 5 (2026-11-05): V4-6 maximum is the source, V4-15 flagged conflicted reviews,
V4-16 unscored submissions."""

import json
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, UserFactory
from documents.models import Document, Review, Reviewer, Submission
from documents.review import compute_document_scores, document_max_points
from documents.tests.factories import SITE_TYPE_NAMES, item_pk, seed_item, seed_standard
from soccer import award_ranking as ar

pytestmark = pytest.mark.django_db


def _config_url(league, kind):
    return reverse(
        "documents:settings",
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


def _rubric_url(league, kind):
    return reverse(
        "documents:review_config",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "item": item_pk(league, kind),
        },
    )


def _payload():
    def question(key, points):
        return {
            "client_key": key,
            "title": key,
            "description": "",
            "scale_least": 1,
            "scale_most": 6,
            "required": True,
            "levels": [{"label": "low", "points": 0}, {"label": "top", "points": points}],
        }

    return [
        {
            "client_key": "b1",
            "title": "Block",
            "weight": 1,
            "questions": [question("q1", 6), question("q2", 1)],
        }
    ]


def test_v4_6_the_maximum_is_the_rubric_sum_and_there_are_no_points_inputs(client, host, league):
    config, _ = seed_item(league, "poster")
    page = client.get(_config_url(league, "poster")).content.decode()
    assert "scoring_max_points" not in page and "bonus" not in page.lower()
    rubric = client.get(_rubric_url(league, "poster")).content.decode()
    assert "scoring_max_points" not in rubric and "bonus" not in rubric.lower()
    assert "Max 30 points" in rubric  # six questions with a top level of 5
    data = {"blocks_json": json.dumps(_payload())}
    assert client.post(_rubric_url(league, "poster"), data).status_code == 302
    config = Document.objects.get(pk=config.pk)
    assert document_max_points(config) == Decimal(7) and "max_points" not in config.scoring
    assert "Max 7 points" in client.get(_rubric_url(league, "poster")).content.decode()


def test_v4_16_the_journal_defaults_to_unscored_and_shows_no_number(league):
    seed_standard(league)
    journal = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["journal"])
    poster = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["poster"])
    assert journal.is_unscored and not poster.is_unscored
    team = TeamFactory(league=league)
    document = Submission.objects.create(portal=team.portal, document=journal)
    reviewer = UserFactory()
    Reviewer.objects.create(user=reviewer, league=league)
    ranking = ar.award_ranking(league)
    assert [c.type.name for c in ranking.unscored_columns] == [SITE_TYPE_NAMES["journal"]]
    assert ranking.rows[0].unscored == {journal.pk: False}
    Review.objects.create(
        submission=document, reviewer=reviewer, scores={}, submitted_at=timezone.now()
    )
    ranking = ar.award_ranking(league)
    row = ranking.rows[0]
    assert row.unscored == {journal.pk: True}
    assert journal.pk not in row.materials and journal.pk not in row.review_only
    assert row.total == 0


def test_v4_16_any_material_can_be_made_unscored(client, host, league):
    config, _ = seed_item(league, "poster")
    data = _post_data(config, unscored="on", counts_toward_ranking="on")
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert config.is_unscored and not config.counts_toward_ranking
    assert [c.type.name for c in ar.award_ranking(league).unscored_columns] == [
        SITE_TYPE_NAMES["poster"]
    ]
    # And back: a scored material again.
    data = _post_data(config, counts_toward_ranking="on")
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert not config.is_unscored and config.counts_toward_ranking


def test_v4_16_the_award_ranking_page_says_reviewed_without_a_number(client, host, league):
    seed_standard(league)
    TeamFactory(league=league)
    page = client.get(
        reverse("soccer:award_ranking", kwargs={"slug": league.tournament.slug, "abbrev": "SOC"})
    ).content.decode()
    assert "(unscored)" in page and "Not reviewed" in page


def test_v4_15_a_review_by_a_later_conflicted_reviewer_still_counts_but_is_flagged(
    client, host, tournament, league
):
    config, _ = seed_item(league, "poster")
    team = TeamFactory(league=league, name="Alpha")
    document = Submission.objects.create(portal=team.portal, document=config)
    reviewer = UserFactory(email="rev@example.org")
    Reviewer.objects.create(user=reviewer, league=league)
    questions = [q for b in config.review_blocks.all() for q in b.questions.all()]
    Review.objects.create(
        submission=document,
        reviewer=reviewer,
        scores={str(q.id): 5 for q in questions},
        submitted_at=timezone.now(),
    )
    status = reverse(
        "documents:review_status",
        kwargs={"slug": tournament.slug, "abbrev": "SOC", "item": item_pk(team.league, "poster")},
    )
    assert "conflict of interest" not in client.get(status).content.decode()
    team.contacts.create(email=reviewer.email, kind="mentor")  # the conflict arrives later
    page = client.get(status).content.decode()
    assert "Reviews with a conflict of interest" in page
    assert "rev@example.org" in page and "Alpha" in page
    assert compute_document_scores(config)[team.pk]["score"] == Decimal("30.00")


def test_n81_saving_a_material_in_the_hand_in_step_returns_to_the_materials_list(
    client, host, league
):
    from core import wizard

    config, _ = seed_item(league, "poster")
    data = _post_data(config)
    url = _config_url(league, "poster")
    # Outside the wizard a save stays on the page.
    assert client.post(url, data).url == url
    wizard.enable(league.tournament)
    wizard.go(league.tournament, wizard.Position("handin"))
    response = client.post(url, data)
    assert response.status_code == 302
    assert response.url == reverse("documents:hub", kwargs={"slug": league.tournament.slug})


def test_the_document_editor_has_general_blocks_rubric_tabs_and_no_status_buttons(
    client, host, league
):
    seed_item(league, "poster")
    page = client.get(_config_url(league, "poster")).content.decode()
    for label in ("General", "Blocks", "Rubric"):
        assert f">{label}</a>" in page
    assert 'aria-current="page">General</a>' in page
    assert ">Status</a>" not in page and "Review queue" not in page
    blocks = client.get(_config_url(league, "poster") + "?tab=blocks").content.decode()
    assert 'aria-current="page">Blocks</a>' in blocks
    rubric = client.get(_rubric_url(league, "poster")).content.decode()
    assert 'aria-current="page">Rubric</a>' in rubric
    assert "Review status" not in rubric and "Review queue" not in rubric


def test_the_status_view_marks_a_hand_in_with_a_submitted_review_as_reviewed(league):
    from documents.submissions import STATUSES, submission_rows

    journal, _ = seed_item(league, "journal")
    team = TeamFactory(league=league)
    document = Submission.objects.create(
        portal=team.portal, document=journal, submitted_at=timezone.now()
    )
    assert [r.status for r in submission_rows(league.tournament)] == ["submitted"]
    Review.objects.create(
        submission=document, reviewer=UserFactory(), scores={}, submitted_at=timezone.now()
    )
    assert [r.status for r in submission_rows(league.tournament)] == ["reviewed"]
    assert "reviewed" in dict(STATUSES)
