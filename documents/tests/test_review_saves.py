"""The review page writes nothing on open; scores and comments save one at a time through the
JSON endpoints (documents.review.ReviewSaveView / ReviewSubmitView)."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, make_rescue_league
from documents.models import Review, Reviewer, Submission
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    post_review_submit,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(tournament):
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required")
    block = ReviewBlockFactory(document=config)
    required = ReviewQuestionFactory(review_block=block, scale_least=1, scale_most=6)
    optional = ReviewQuestionFactory(
        review_block=block, scale_least=0, scale_most=10, required=False
    )
    team = TeamFactory(league=league, name="Alpha")
    submission = SubmissionFactory(team=team, document=config, submitted_at=timezone.now())
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "block": block,
        "required": required,
        "optional": optional,
        "team": team,
        "submission": submission,
        "user": reviewer.user,
        "reviewer": reviewer,
    }


def _url(world, page, team=None):
    return reverse(
        f"documents:review_{page}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": (team or world["team"]).pk,
        },
    )


def _save(client, world, kind, key, value, team=None):
    return client.post(
        _url(world, "save", team),
        json.dumps({"kind": kind, "key": str(key), "value": value}),
        content_type="application/json",
    )


def _submit(client, world):
    return post_review_submit(client, _url(world, "submit"), world["submission"])


def _counts():
    return Submission.objects.count(), Review.objects.count()


def test_get_writes_nothing(client, world):
    client.force_login(world["user"])
    before = _counts()
    assert client.get(_url(world, "team")).status_code == 200
    assert _counts() == before


def test_organizer_who_does_not_review_gets_403(client, world, host):
    client.force_login(host)
    before = _counts()
    assert client.get(_url(world, "team")).status_code == 403
    assert _save(client, world, "score", world["required"].id, 3).status_code == 403
    assert client.post(_url(world, "submit")).status_code == 403
    assert _counts() == before


def test_unsubmitted_team_is_404_and_no_rows(client, world):
    draft_only = TeamFactory(league=world["league"], name="Bravo")
    Submission.objects.create(team=draft_only, document=world["config"], answers={"x": "1"})
    never_opened = TeamFactory(league=world["league"], name="Charlie")
    client.force_login(world["user"])
    before = _counts()
    for team in (draft_only, never_opened):
        assert client.get(_url(world, "team", team)).status_code == 404
        assert _save(client, world, "score", world["required"].id, 3, team).status_code == 404
        assert client.post(_url(world, "submit", team)).status_code == 404
    assert _counts() == before


def test_first_save_creates_review_with_reviewed_version(client, world):
    client.force_login(world["user"])
    assert not Review.objects.exists()
    response = _save(client, world, "score", world["required"].id, 4)
    assert response.status_code == 200
    data = response.json()
    assert data.pop("revision")
    assert data == {"saved": True, "scored": 1, "total": 2}
    review = Review.objects.get()
    assert review.scores == {str(world["required"].id): 4}
    assert review.reviewed_version == world["submission"].submitted_version()
    assert review.submitted_at is None
    assert Submission.objects.count() == 1


def test_save_score_rejects_value_outside_scale(client, world):
    client.force_login(world["user"])
    for bad in (7, 0, "x", 2.5, True, "9" * 5000):
        response = _save(client, world, "score", world["required"].id, bad)
        assert response.status_code == 400 and response.json()["error"]
    assert not Review.objects.exists()


def test_save_score_empty_removes_score(client, world):
    client.force_login(world["user"])
    _save(client, world, "score", world["required"].id, 4)
    _save(client, world, "score", world["optional"].id, 7)
    response = _save(client, world, "score", world["required"].id, None)
    assert response.status_code == 200 and response.json()["scored"] == 1
    assert Review.objects.get().scores == {str(world["optional"].id): 7}


def test_save_comment_stored_under_block_id_and_overall(client, world):
    client.force_login(world["user"])
    assert _save(client, world, "comment", world["block"].id, "Nice").status_code == 200
    assert _save(client, world, "comment", "overall", "Good team").status_code == 200
    review = Review.objects.get()
    assert review.comments == {str(world["block"].id): "Nice", "overall": "Good team"}
    _save(client, world, "comment", "overall", "  ")
    review.refresh_from_db()
    assert review.comments == {str(world["block"].id): "Nice"}
    assert _save(client, world, "comment", "overall", "x" * 5001).status_code == 400
    assert _save(client, world, "comment", "999999", "x").status_code == 400


def test_save_on_submitted_review_is_409_with_reopen_message(client, world):
    client.force_login(world["user"])
    _save(client, world, "score", world["required"].id, 4)
    assert _submit(client, world).status_code == 200
    response = _save(client, world, "score", world["required"].id, 2)
    assert response.status_code == 409
    assert response.json()["error"] == "This review was submitted. Ask an organizer to reopen it."
    assert Review.objects.get().scores == {str(world["required"].id): 4}


def test_submit_lists_missing_required_and_sets_nothing(client, world):
    client.force_login(world["user"])
    response = _submit(client, world)
    assert response.status_code == 400
    assert response.json()["missing"] == [
        {
            "question_id": str(world["required"].id),
            "title": world["required"].title,
            "block_title": world["block"].title,
        }
    ]
    assert not Review.objects.exists()
    _save(client, world, "score", world["optional"].id, 3)
    assert _submit(client, world).status_code == 400
    review = Review.objects.get()
    assert review.submitted_at is None


def test_submit_sets_submitted_at_and_reviewed_version(client, world):
    client.force_login(world["user"])
    _save(client, world, "score", world["required"].id, 5)
    response = _submit(client, world)
    assert response.status_code == 200
    assert response.json()["next_url"].endswith("/documents/my-reviews/")
    assert response.json()["submitted_at"]
    review = Review.objects.get()
    assert review.submitted_at is not None
    assert review.reviewed_version == world["submission"].submitted_version()


def test_submit_without_the_page_version_is_refused(client, world):
    """An old cached script sends no version: it cannot tell the server what the reviewer saw."""
    client.force_login(world["user"])
    _save(client, world, "score", world["required"].id, 5)
    for body in ("", json.dumps({}), json.dumps({"version": None}), "not json"):
        response = client.post(_url(world, "submit"), body, content_type="application/json")
        assert response.status_code == 409
        assert response.json()["error"] == "This page is out of date. Reload it, then submit again."
    assert Review.objects.get().submitted_at is None


def test_unassigned_reviewer_cannot_save_other_block(client, world):
    other = ReviewBlockFactory(document=world["config"])
    other_question = ReviewQuestionFactory(review_block=other, scale_least=1, scale_most=6)
    client.force_login(world["user"])
    assert _save(client, world, "score", world["required"].id, 3).status_code == 200
    assert _save(client, world, "score", other_question.id, 3).status_code == 400
    assert _save(client, world, "comment", other.id, "x").status_code == 400
    assert Review.objects.get().scores == {str(world["required"].id): 3}
    # A reviewer assigned nothing in a document where others are assigned is refused outright.
    stranger = ReviewerFactory(league=world["league"])
    client.force_login(stranger.user)
    assert _save(client, world, "score", world["required"].id, 3).status_code == 403
    assert Review.objects.filter(reviewer=stranger.user).count() == 0


def test_conflicted_reviewer_is_refused(client, world):
    from documents.tests.factories import set_mentor

    set_mentor(world["team"], world["user"].email)
    client.force_login(world["user"])
    assert _save(client, world, "score", world["required"].id, 3).status_code == 403
    assert client.post(_url(world, "submit")).status_code == 403
    assert not Review.objects.exists()


def test_archived_tournament_refuses_saves(client, world):
    client.force_login(world["user"])
    world["tournament"].is_archived = True
    world["tournament"].save()
    assert client.get(_url(world, "team")).status_code == 200
    assert _save(client, world, "score", world["required"].id, 3).status_code == 423
    assert client.post(_url(world, "submit")).status_code == 423
    assert not Review.objects.exists()
    assert Reviewer.objects.filter(user=world["user"]).exists()


@pytest.mark.parametrize("cleared", [None, ""])
def test_an_optional_leveled_question_can_be_cleared(client, world, cleared):
    question = ReviewQuestionFactory(
        review_block=world["block"],
        required=False,
        scale_least=0,
        scale_most=5,
        levels=[{"label": "No", "points": 0}, {"label": "Yes", "points": 3}],
    )
    client.force_login(world["user"])
    assert _save(client, world, "score", question.pk, 3).status_code == 200
    assert Review.objects.get().scores[str(question.pk)] == 3
    assert _save(client, world, "score", question.pk, cleared).status_code == 200
    assert str(question.pk) not in Review.objects.get().scores


def test_stale_review_cannot_overwrite_a_score_or_submit_unseen_changes(client, world):
    client.force_login(world["user"])
    key = str(world["required"].id)
    assert _save(client, world, "score", key, 3).status_code == 200
    previous = client.get(_url(world, "team")).context["review_revisions"]
    item = {"kind": "score", "key": key, "revision": previous[f"q:{key}"]}
    url = _url(world, "save")
    saved = client.post(url, item | {"value": 4}, content_type="application/json")
    assert saved.status_code == 200
    stale = client.post(url, item | {"value": 5}, content_type="application/json")
    assert stale.status_code == 409
    submit = {"version": world["submission"].submitted_version().pk, "revisions": previous}
    assert (
        client.post(_url(world, "submit"), submit, content_type="application/json").status_code
        == 409
    )
    review = Review.objects.get()
    assert review.submitted_at is None and review.scores[key] == 4
    previous[f"q:{key}"] = saved.json()["revision"]
    assert (
        client.post(_url(world, "submit"), submit, content_type="application/json").status_code
        == 200
    )
