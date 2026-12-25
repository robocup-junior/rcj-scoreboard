"""The review page writes nothing on open; scores and comments save one at a time through the
JSON endpoints (documents.review.ReviewSaveView / ReviewSubmitView)."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Review, Reviewer, Submission
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    login_host,
    post_review_submit,
    set_mentor,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    tournament = TournamentFactory()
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


world = module_world(build_world)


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


@pytest.mark.sweep
def test_the_review_endpoints_refuse_whoever_may_not_review_and_write_nothing(client, world):
    """Slow: one world, then every refusal in turn (a login and a few requests each)."""
    client.force_login(world["user"])

    # A team that never handed in is not there for a reviewer.
    draft_only = TeamFactory(league=world["league"], name="Bravo")
    Submission.objects.create(team=draft_only, document=world["config"], answers={"x": "1"})
    never_opened = TeamFactory(league=world["league"], name="Charlie")
    before = _counts()
    for team in (draft_only, never_opened):
        assert client.get(_url(world, "team", team)).status_code == 404
        assert _save(client, world, "score", world["required"].id, 3, team).status_code == 404
        assert client.post(_url(world, "submit", team)).status_code == 404
    assert _counts() == before

    # A reviewer assigned nothing in a document where others are assigned is refused outright.
    stranger = ReviewerFactory(league=world["league"])
    client.force_login(stranger.user)
    assert _save(client, world, "score", world["required"].id, 3).status_code == 403
    assert Review.objects.filter(reviewer=stranger.user).count() == 0

    # An organizer who does not review gets 403 on every endpoint.
    login_host(client, world["tournament"])
    before = _counts()
    assert client.get(_url(world, "team")).status_code == 403
    assert _save(client, world, "score", world["required"].id, 3).status_code == 403
    assert client.post(_url(world, "submit")).status_code == 403
    assert _counts() == before

    client.force_login(world["user"])
    # An archived tournament can still be read, not changed.
    world["tournament"].is_archived = True
    world["tournament"].save()
    assert client.get(_url(world, "team")).status_code == 200
    assert _save(client, world, "score", world["required"].id, 3).status_code == 423
    assert client.post(_url(world, "submit")).status_code == 423
    assert not Review.objects.exists()
    assert Reviewer.objects.filter(user=world["user"]).exists()

    # A reviewer in conflict with the team cannot submit either.
    world["tournament"].is_archived = False
    world["tournament"].save()
    set_mentor(world["team"], world["user"].email)
    assert client.post(_url(world, "submit")).status_code == 403
    assert not Review.objects.exists()


def test_scores_and_comments_save_one_at_a_time_and_the_submit_locks_the_review(client, world):
    """Slow: one world, then a review walked from the first save to the locked submit."""
    required, optional, block = world["required"], world["optional"], world["block"]
    client.force_login(world["user"])
    for bad in (7, 0, "x", 2.5, True, "9" * 5000):
        response = _save(client, world, "score", required.id, bad)
        assert response.status_code == 400 and response.json()["error"]
    assert not Review.objects.exists()
    response = _submit(client, world)
    assert response.status_code == 400
    assert response.json()["missing"] == [
        {"question_id": str(required.id), "title": required.title, "block_title": block.title}
    ]
    assert not Review.objects.exists()

    response = _save(client, world, "score", required.id, 4)
    assert response.status_code == 200
    data = response.json()
    assert data.pop("revision")
    assert data == {"saved": True, "scored": 1, "total": 2}
    review = Review.objects.get()
    assert review.scores == {str(required.id): 4}
    assert review.reviewed_version == world["submission"].submitted_version()
    assert review.submitted_at is None
    assert Submission.objects.count() == 1

    _save(client, world, "score", optional.id, 7)
    response = _save(client, world, "score", required.id, None)
    assert response.status_code == 200 and response.json()["scored"] == 1
    assert Review.objects.get().scores == {str(optional.id): 7}
    assert _submit(client, world).status_code == 400, "an optional score is not enough"
    assert Review.objects.get().submitted_at is None
    _save(client, world, "score", required.id, 3)

    assert _save(client, world, "comment", block.id, "Nice").status_code == 200
    assert _save(client, world, "comment", "overall", "Good team").status_code == 200
    review.refresh_from_db()
    assert review.comments == {str(block.id): "Nice", "overall": "Good team"}
    _save(client, world, "comment", "overall", "  ")
    review.refresh_from_db()
    assert review.comments == {str(block.id): "Nice"}
    assert _save(client, world, "comment", "overall", "x" * 5001).status_code == 400
    assert _save(client, world, "comment", "999999", "x").status_code == 400

    question = ReviewQuestionFactory(
        review_block=block,
        required=False,
        scale_least=0,
        scale_most=5,
        levels=[{"label": "No", "points": 0, "to": 0}, {"label": "Yes", "points": 3, "to": 5}],
    )
    # Level ranges with a gap offer only their own numbers.
    assert _save(client, world, "score", question.pk, 2).status_code == 400
    assert _save(client, world, "score", question.pk, 5).status_code == 200
    assert Review.objects.get().scores[str(question.pk)] == 5
    for cleared in (None, ""):
        assert _save(client, world, "score", question.pk, 3).status_code == 200
        assert Review.objects.get().scores[str(question.pk)] == 3
        assert _save(client, world, "score", question.pk, cleared).status_code == 200
        assert str(question.pk) not in Review.objects.get().scores

    other = ReviewBlockFactory(document=world["config"])  # a section nobody assigned this reviewer
    other_question = ReviewQuestionFactory(review_block=other, scale_least=1, scale_most=6)
    assert _save(client, world, "score", other_question.id, 3).status_code == 400
    assert _save(client, world, "comment", other.id, "x").status_code == 400
    assert Review.objects.get().scores == {str(required.id): 3, str(optional.id): 7}
    other.delete()

    # A submit needs the page's version: an old cached script cannot say what the reviewer saw.
    for body in ("", json.dumps({}), json.dumps({"version": None}), "not json"):
        response = client.post(_url(world, "submit"), body, content_type="application/json")
        assert response.status_code == 409
        assert response.json()["error"] == "This page is out of date. Reload it, then submit again."
    assert Review.objects.get().submitted_at is None

    # A page that never saw another tab's save can neither overwrite it nor submit over it.
    key = str(required.id)
    previous = client.get(_url(world, "team")).context["review_revisions"]
    item = {"kind": "score", "key": key, "revision": previous[f"q:{key}"]}
    url = _url(world, "save")
    saved = client.post(url, item | {"value": 4}, content_type="application/json")
    assert saved.status_code == 200
    stale = client.post(url, item | {"value": 5}, content_type="application/json")
    assert stale.status_code == 409
    submit = {"version": world["submission"].submitted_version().pk, "revisions": previous}
    submit_url = _url(world, "submit")
    assert client.post(submit_url, submit, content_type="application/json").status_code == 409
    review = Review.objects.get()
    assert review.submitted_at is None and review.scores[key] == 4
    previous[f"q:{key}"] = saved.json()["revision"]
    response = client.post(submit_url, submit, content_type="application/json")
    assert response.status_code == 200
    assert response.json()["next_url"].endswith("/documents/my-reviews/")
    assert response.json()["submitted_at"]
    review.refresh_from_db()
    assert review.submitted_at is not None
    assert review.reviewed_version == world["submission"].submitted_version()

    response = _save(client, world, "score", required.id, 2)
    assert response.status_code == 409
    assert response.json()["error"] == "This review was submitted. Ask an organizer to reopen it."
    assert client.post(submit_url, submit, content_type="application/json").status_code == 409
    again = Review.objects.get()
    assert again.scores[key] == 4 and again.submitted_at == review.submitted_at
