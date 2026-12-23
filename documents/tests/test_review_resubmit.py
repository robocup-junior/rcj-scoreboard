"""A team's newer version reopens the reviews on it: scores and comments are kept, the changed
document sections are marked "Changed" (no diff), My reviews says Changed until the reviewer
submits again, and a page left open across the resubmission is not silently overwritten."""

import json
from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.models import (
    Document,
    Review,
    Reviewer,
    Submission,
    SubmissionFile,
    SubmissionVersion,
)
from documents.review_changes import changed_block_ids
from documents.submit import submit
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFileFactory,
    post_review_submit,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db

BLOCKS = [
    {
        "block_id": "b_robot",
        "title": "Robot",
        "questions": [
            {"question_id": "q_text", "type": "input", "title": "Describe the robot"},
            {"question_id": "q_note", "type": "explanationOnly", "title": "Read this first"},
        ],
    },
    {
        "block_id": "b_pick",
        "title": "Strategy",
        "questions": [
            {
                "question_id": "q_pick",
                "type": "choice",
                "title": "Which one",
                "options": [{"key": "a", "label": "Option A"}, {"key": "b", "label": "Option B"}],
            }
        ],
    },
    {
        "block_id": "b_poster",
        "title": "Poster",
        "questions": [
            {"question_id": "q_pdf", "type": "file", "formats": ["pdf"], "title": "Poster"}
        ],
    },
    {
        "block_id": "b_same",
        "title": "Links",
        "questions": [{"question_id": "q_link", "type": "url", "title": "Video"}],
    },
]
FIRST = {"q_text": "<p>One</p>", "q_pick": ["a"], "q_link": "https://example.test/v"}


def build_world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required", blocks=BLOCKS)
    rubric = ReviewBlockFactory(document=config, title="Design")
    question = ReviewQuestionFactory(review_block=rubric, scale_least=1, scale_most=6)
    team = TeamFactory(league=league, name="Alpha")
    submission = Submission.objects.create(team=team, document=config, answers=dict(FIRST))
    SubmissionFileFactory(submission=submission, question_id="q_pdf", file__filename="first.pdf")
    first = submit(submission, None).version
    first.saved_at -= timedelta(hours=1)  # handed in earlier: "newest" never hangs on a tick
    first.save(update_fields=["saved_at"])
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=rubric, reviewer=reviewer)
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "rubric": rubric,
        "question": question,
        "team": team,
        "submission": submission,
        "first": first,
        "reviewer": reviewer,
        "user": reviewer.user,
    }


world = module_world(build_world)


def _review(world, user=None, **fields):
    fields.setdefault("reviewed_version", world["first"])
    fields.setdefault("scores", {str(world["question"].id): 4})
    return ReviewFactory(submission=world["submission"], reviewer=user or world["user"], **fields)


def _resubmit(world, **answers):
    """The team changes ``answers`` and submits; the new version."""
    submission = Submission.objects.get(pk=world["submission"].pk)
    submission.answers = {**submission.answers, **answers}
    submission.save()
    result = submit(submission, None)
    assert not result.missing and result.version is not None
    return result.version


def _url(world, page):
    return reverse(
        f"documents:review_{page}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": world["team"].pk,
        },
    )


def _post(client, world, page, body=None):
    return client.post(
        _url(world, page),
        json.dumps(body) if body is not None else "",
        content_type="application/json",
    )


def _score(client, world, value, version=None):
    body = {"kind": "score", "key": str(world["question"].id), "value": value}
    if version is not None:
        body["version"] = version
    return _post(client, world, "save", body)


def _submit_page(client, world):
    """Submit as the page does, saying which (newest) version it shows."""
    return post_review_submit(client, _url(world, "submit"), world["submission"])


def _doc_block(html, block_id):
    """The document-pane markup of one block (up to the next block)."""
    start = html.index(f'data-block-id="{block_id}"')
    end = html.find("review-doc-block", start)
    return html[start : end if end != -1 else len(html)]


@pytest.mark.sweep
def test_changed_block_ids_only_blocks_with_different_answers(world):
    first = SubmissionVersion(
        answers={**FIRST, "q_note": "ignored"},
        files=[{"question_id": "q_pdf", "name": "a/first.pdf", "original_name": "first.pdf"}],
    )
    same = SubmissionVersion(answers=dict(FIRST), files=list(first.files))
    changed = SubmissionVersion(
        answers={**FIRST, "q_text": "<p>Two</p>", "q_pick": ["b"], "q_note": "still ignored"},
        files=[{"question_id": "q_pdf", "name": "a/second.pdf", "original_name": "second.pdf"}],
    )
    only_note = SubmissionVersion(answers={**FIRST, "q_note": "x"}, files=list(first.files))
    one_more = SubmissionVersion(
        answers=dict(FIRST),
        files=[*first.files, {"question_id": "q_pdf", "name": "a/b.pdf", "original_name": "b.pdf"}],
    )

    config = world["config"]
    assert changed_block_ids(config, first, changed) == {"b_robot", "b_pick", "b_poster"}
    assert changed_block_ids(config, first, same) == set()
    assert changed_block_ids(config, first, only_note) == set()  # explanation texts are no answers
    assert changed_block_ids(config, first, one_more) == {"b_poster"}  # a file added
    assert changed_block_ids(config, None, changed) == set()


@pytest.mark.sweep
def test_changed_block_ids_treats_every_empty_answer_alike(world):
    """A question cleared, never filled or stored as ""/[]/None/blank text is no change; a
    scale answer of 0 is an answer."""
    config = world["config"]
    config.blocks = [
        {
            "block_id": "b",
            "title": "B",
            "questions": [
                {"question_id": "q_text", "type": "input", "title": "Text"},
                {"question_id": "q_pick", "type": "choice", "title": "Pick", "options": []},
                {"question_id": "q_scale", "type": "scale", "title": "Scale"},
            ],
        }
    ]
    missing = SubmissionVersion(answers={})
    for empty in ("", "   ", [], None):
        blank = SubmissionVersion(answers={"q_text": empty, "q_pick": empty})
        assert changed_block_ids(config, missing, blank) == set()
        assert changed_block_ids(config, blank, missing) == set()
    zero = SubmissionVersion(answers={"q_scale": 0})
    assert changed_block_ids(config, missing, zero) == {"b"}
    assert changed_block_ids(config, zero, SubmissionVersion(answers={"q_scale": 1})) == {"b"}


@pytest.mark.sweep
def test_a_resubmission_reopens_the_reviews_it_should_and_nothing_else(world):
    """One new version, four reviewers in different states: the submitted review goes back to
    the reviewer (scores and comments kept), a draft is only marked changed, a declared
    conflict and a removed reviewer are left alone."""
    now = timezone.now()
    users = [ReviewerFactory(league=world["league"]).user for _ in range(4)]
    comments = {str(world["rubric"].id): "Block note", "overall": "Overall note"}
    submitted = _review(
        world, user=users[0], submitted_at=now - timedelta(hours=2), comments=comments
    )
    draft = _review(world, user=users[1])
    conflicted = _review(world, user=users[2], submitted_at=now, conflict_declared_at=now)
    removed = _review(world, user=users[3], submitted_at=now)
    Reviewer.objects.filter(user=users[3]).delete()
    # The first version of a team's submission touches no review.
    fresh = Submission.objects.create(
        team=TeamFactory(league=world["league"], name="Bravo"),
        document=world["config"],
        answers=dict(FIRST),
    )
    stray = ReviewFactory(submission=fresh, reviewer=users[0], scores={"1": 3})
    assert submit(fresh, None).version is not None
    stray.refresh_from_db()
    assert stray.changed_at is None and stray.reopened_at is None

    version = _resubmit(world, q_text="<p>Two</p>")

    scores = {str(world["question"].id): 4}
    submitted.refresh_from_db()
    assert submitted.submitted_at is None
    assert submitted.reopened_at is not None and submitted.changed_at == submitted.reopened_at
    assert submitted.scores == scores and submitted.comments == comments
    assert submitted.reviewed_version == world["first"] != version
    entry = LogEntry.objects.get(
        content_type__model="review",
        object_pk=str(submitted.pk),
        action=LogEntry.Action.UPDATE,
    )
    assert {"submitted_at", "changed_at", "reopened_at"} <= set(entry.changes)
    draft.refresh_from_db()
    assert draft.changed_at is not None, "a draft is marked changed"
    assert draft.submitted_at is None and draft.reopened_at is None and draft.scores == scores
    for untouched in (conflicted, removed):
        untouched.refresh_from_db()
        assert untouched.submitted_at is not None
        assert untouched.changed_at is None and untouched.reopened_at is None

    # Handing in again without a change makes no new version and reopens nothing more.
    changed_at = submitted.changed_at
    again = submit(Submission.objects.get(pk=world["submission"].pk), None)
    assert again.version == version and world["submission"].versions.count() == 2
    submitted.refresh_from_db()
    assert submitted.changed_at == changed_at


def test_the_review_page_my_reviews_and_the_status_say_changed_until_the_reviewer_submits(
    client, world
):
    """Slow: three views of one resubmission, then the late flag, each a login and a page."""
    _review(world, submitted_at=timezone.now())
    client.force_login(world["user"])
    html = client.get(_url(world, "team")).content.decode()
    assert "Changed" not in html and "newer version" not in html, "unchanged: no marks"
    assert "submitted late" not in html
    SubmissionFile.objects.filter(submission=world["submission"]).delete()
    SubmissionFileFactory(
        submission=world["submission"], question_id="q_pdf", file__filename="second.pdf"
    )
    _resubmit(world, q_pick=["b"])
    slug = world["tournament"].slug
    my_reviews_url = reverse("documents:my_reviews", kwargs={"slug": slug})

    html = client.get(_url(world, "team")).content.decode()

    for block_id in ("b_pick", "b_poster"):
        assert '<span class="pill accent">Changed</span>' in _doc_block(html, block_id)
        assert f'href="#block-{block_id}" class="is-changed"' in html
    for block_id in ("b_robot", "b_same"):
        assert "Changed" not in _doc_block(html, block_id)
        assert f'href="#block-{block_id}">' in html
    assert "The team handed in a newer version" in html
    assert "no longer be changed" not in html  # reopened: it can be edited again
    my_reviews = client.get(my_reviews_url).content.decode()
    assert '<span class="pill accent">Changed</span>' in my_reviews

    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=world["tournament"], role="host")
    client.force_login(host)
    status = client.get(reverse("documents:submissions", kwargs={"slug": slug})).content.decode()
    assert '<span class="pill accent">Changed</span>' in status
    assert "In progress &middot;" not in status and "In progress ·" not in status
    overview = client.get(
        reverse(
            "documents:review_overview",
            kwargs={
                "slug": slug,
                "abbrev": world["league"].abbrev,
                "pk": world["config"].pk,
                "team_pk": world["team"].pk,
            },
        )
    ).content.decode()
    assert '<span class="pill accent">Changed</span>' in overview

    # The reviewer submits the newest version: Changed goes everywhere.
    client.force_login(world["user"])
    newest = world["submission"].submitted_version()
    response = _post(client, world, "submit", {"version": newest.pk})
    assert response.status_code == 200
    review = Review.objects.get()
    assert review.reviewed_version == newest and review.submitted_at is not None
    assert "Changed</span>" not in client.get(my_reviews_url).content.decode()
    assert "Changed" not in client.get(_url(world, "team")).content.decode()

    # A late resubmission reopens the review and the page says it was late.
    config = world["config"]
    config.default_deadline = timezone.now() - timedelta(hours=1)
    config.late_policy = Document.LatePolicy.ACCEPT_LATE
    config.save()
    assert _resubmit(world, q_text="<p>Late</p>").late is True
    review.refresh_from_db()
    assert review.submitted_at is None and review.reopened_at is not None
    assert "submitted late" in client.get(_url(world, "team")).content.decode()


@pytest.mark.sweep
def test_a_tab_opened_before_a_resubmission_never_overwrites_or_clears_changed_unseen(
    client, world
):
    """A first save or a submit from a page that never showed the newer version is refused
    (nothing is created, the message says why); a review that has its version keeps taking
    saves from an old tab and keeps Changed; a tab of a still submitted review is refused."""
    client.force_login(world["user"])
    first = world["first"]
    assert f'data-version="{first.pk}"' in client.get(_url(world, "team")).content.decode()
    second = _resubmit(world, q_text="<p>Two</p>")

    stale = _score(client, world, 4, version=first.pk)

    assert stale.status_code == 409 and "newer version" in stale.json()["error"]
    assert not Review.objects.exists()
    assert _score(client, world, 4, version=second.pk).status_code == 200
    assert Review.objects.get().reviewed_version == second

    third = _resubmit(world, q_pick=["b"])
    stale = _post(client, world, "submit", {"version": second.pk})
    assert stale.status_code == 409 and "newer version" in stale.json()["error"]
    review = Review.objects.get()
    assert review.submitted_at is None and review.reviewed_version == second
    assert f'data-version="{third.pk}"' in client.get(_url(world, "team")).content.decode()
    assert _post(client, world, "submit", {"version": third.pk}).status_code == 200
    assert Review.objects.get().reviewed_version == third

    _resubmit(world, q_link="https://example.test/w")
    saved = _score(client, world, 5, version=third.pk)  # the old tab keeps scoring
    assert saved.status_code == 200 and saved.json()["saved"] is True
    review = Review.objects.get()
    assert review.scores == {str(world["question"].id): 5}
    assert review.submitted_at is None and review.changed_at is not None
    assert review.reviewed_version == third, "its version is not moved to the newest"

    assert _submit_page(client, world).status_code == 200  # submitted again ...
    refused = _score(client, world, 2)  # ... another tab still saves
    assert refused.status_code == 409
    assert "submitted" in refused.json()["error"] and "reopen" in refused.json()["error"]
    assert Review.objects.get().scores == {str(world["question"].id): 5}
