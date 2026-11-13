"""A team's newer version reopens the reviews on it: scores and comments are kept, the changed
document sections are marked "Changed" (no diff), My reviews says Changed until the reviewer
submits again, and a page left open across the resubmission is not silently overwritten."""

import json
from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import (
    Document,
    Review,
    Reviewer,
    Submission,
    SubmissionFile,
    SubmissionVersion,
)
from documents.review_changes import changed_block_ids, reopen_reviews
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
        "questions": [{"question_id": "q_pdf", "type": "pdf", "title": "Poster"}],
    },
    {
        "block_id": "b_same",
        "title": "Links",
        "questions": [{"question_id": "q_link", "type": "url", "title": "Video"}],
    },
]
FIRST = {"q_text": "<p>One</p>", "q_pick": ["a"], "q_link": "https://example.test/v"}


@pytest.fixture
def world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required", blocks=BLOCKS)
    rubric = ReviewBlockFactory(league=league, document=config, title="Design")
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


def _review(world, **fields):
    fields.setdefault("reviewed_version", world["first"])
    fields.setdefault("scores", {str(world["question"].id): 4})
    return ReviewFactory(submission=world["submission"], reviewer=world["user"], **fields)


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

    config = world["config"]
    assert changed_block_ids(config, first, changed) == {"b_robot", "b_pick", "b_poster"}
    assert changed_block_ids(config, first, same) == set()
    assert changed_block_ids(config, first, only_note) == set()  # explanation texts are no answers
    assert changed_block_ids(config, None, changed) == set()


def test_changed_block_ids_file_name_alone_marks_the_block(world):
    old = SubmissionVersion(answers=dict(FIRST), files=[])
    new = SubmissionVersion(
        answers=dict(FIRST),
        files=[{"question_id": "q_pdf", "name": "a/x.pdf", "original_name": "x.pdf"}],
    )
    assert changed_block_ids(world["config"], old, new) == {"b_poster"}
    assert changed_block_ids(world["config"], new, old) == {"b_poster"}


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


def test_resubmit_reopens_submitted_reviews_keeping_scores_and_comments(world):
    submitted = timezone.now() - timedelta(hours=2)
    review = _review(
        world,
        submitted_at=submitted,
        comments={str(world["rubric"].id): "Block note", "overall": "Overall note"},
    )

    version = _resubmit(world, q_text="<p>Two</p>")

    review.refresh_from_db()
    assert review.submitted_at is None
    assert review.reopened_at is not None and review.changed_at == review.reopened_at
    assert review.scores == {str(world["question"].id): 4}
    assert review.comments == {str(world["rubric"].id): "Block note", "overall": "Overall note"}
    assert review.reviewed_version == world["first"] != version


def test_reopen_is_logged(world):
    review = _review(world, submitted_at=timezone.now())

    _resubmit(world, q_text="<p>Two</p>")

    entry = LogEntry.objects.get(
        content_type__model="review", object_pk=str(review.pk), action=LogEntry.Action.UPDATE
    )
    assert {"submitted_at", "changed_at", "reopened_at"} <= set(entry.changes)


def test_resubmit_marks_in_progress_review_changed_without_touching_submitted_at(world):
    review = _review(world)  # a draft: never submitted

    _resubmit(world, q_text="<p>Two</p>")

    review.refresh_from_db()
    assert review.changed_at is not None
    assert review.submitted_at is None and review.reopened_at is None
    assert review.scores == {str(world["question"].id): 4}


def test_reopen_reviews_counts_the_reviews_it_touched(world):
    _review(world, submitted_at=timezone.now())
    ReviewFactory(
        submission=world["submission"],
        reviewer=ReviewerFactory(league=world["league"]).user,
        reviewed_version=world["first"],
    )
    version = world["submission"].record_version(at=timezone.now())

    assert reopen_reviews(world["submission"], version) == 2
    assert Review.objects.filter(changed_at__isnull=False).count() == 2


def test_first_version_touches_no_review(world):
    draft = Submission.objects.create(
        team=TeamFactory(league=world["league"], name="Bravo"),
        document=world["config"],
        answers=dict(FIRST),
    )
    stray = ReviewFactory(submission=draft, reviewer=world["user"], scores={"1": 3})

    assert submit(draft, None).version is not None

    stray.refresh_from_db()
    assert stray.changed_at is None and stray.reopened_at is None


def test_double_submit_no_new_version_no_reopen(world):
    review = _review(world, submitted_at=timezone.now())
    submission = Submission.objects.get(pk=world["submission"].pk)

    again = submit(submission, None)

    assert again.version == world["first"]
    assert submission.versions.count() == 1
    review.refresh_from_db()
    assert review.submitted_at is not None
    assert review.changed_at is None and review.reopened_at is None


def test_late_resubmit_reopens_and_page_says_submitted_late(client, world):
    review = _review(world, submitted_at=timezone.now())
    client.force_login(world["user"])
    assert "submitted late" not in client.get(_url(world, "team")).content.decode()
    config = world["config"]
    config.default_deadline = timezone.now() - timedelta(hours=1)
    config.late_policy = Document.LatePolicy.ACCEPT_LATE
    config.save()

    version = _resubmit(world, q_text="<p>Late</p>")

    assert version.late is True
    review.refresh_from_db()
    assert review.submitted_at is None and review.reopened_at is not None
    assert "submitted late" in client.get(_url(world, "team")).content.decode()


def test_removed_reviewer_review_not_reopened(world):
    review = _review(world, submitted_at=timezone.now())
    Reviewer.objects.filter(user=world["user"]).delete()

    _resubmit(world, q_text="<p>Two</p>")

    review.refresh_from_db()
    assert review.submitted_at is not None
    assert review.changed_at is None and review.reopened_at is None


def test_declared_conflict_review_not_reopened(world):
    review = _review(world, submitted_at=timezone.now(), conflict_declared_at=timezone.now())

    _resubmit(world, q_text="<p>Two</p>")

    review.refresh_from_db()
    assert review.submitted_at is not None
    assert review.changed_at is None and review.reopened_at is None


def test_review_page_marks_changed_blocks_and_my_reviews_shows_changed_pill(client, world):
    _review(world, submitted_at=timezone.now())
    SubmissionFile.objects.filter(submission=world["submission"]).delete()
    SubmissionFileFactory(
        submission=world["submission"], question_id="q_pdf", file__filename="second.pdf"
    )
    _resubmit(world, q_pick=["b"])
    client.force_login(world["user"])

    html = client.get(_url(world, "team")).content.decode()

    for block_id in ("b_pick", "b_poster"):
        assert '<span class="pill accent">Changed</span>' in _doc_block(html, block_id)
        assert f'href="#block-{block_id}" class="is-changed"' in html
    for block_id in ("b_robot", "b_same"):
        assert "Changed" not in _doc_block(html, block_id)
        assert f'href="#block-{block_id}">' in html
    assert "The team handed in a newer version" in html
    assert "no longer be changed" not in html  # reopened: it can be edited again
    my_reviews = client.get(
        reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug})
    ).content.decode()
    assert '<span class="pill accent">Changed</span>' in my_reviews


def test_page_of_an_unchanged_review_has_no_changed_marks(client, world):
    _review(world, submitted_at=timezone.now())
    client.force_login(world["user"])

    html = client.get(_url(world, "team")).content.decode()

    assert "Changed" not in html and "newer version" not in html


def test_reviewer_submit_clears_changed(client, world):
    _review(world, submitted_at=timezone.now())
    newest = _resubmit(world, q_text="<p>Two</p>")
    client.force_login(world["user"])
    my_reviews = reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug})
    assert "Changed</span>" in client.get(my_reviews).content.decode()

    response = _post(client, world, "submit", {"version": newest.pk})

    assert response.status_code == 200
    review = Review.objects.get()
    assert review.reviewed_version == newest and review.submitted_at is not None
    assert "Changed</span>" not in client.get(my_reviews).content.decode()
    assert "Changed" not in client.get(_url(world, "team")).content.decode()


def test_stale_tab_save_after_resubmit(client, world):
    """A tab opened before the resubmission keeps saving into the reopened review; a tab of a
    review that is still submitted gets the refusal message, nothing is dropped silently."""
    client.force_login(world["user"])
    assert _score(client, world, 3).status_code == 200  # the page a tab was opened on
    assert _submit_page(client, world).status_code == 200
    _resubmit(world, q_text="<p>Two</p>")

    saved = _score(client, world, 5, version=world["first"].pk)  # the stale tab keeps scoring

    assert saved.status_code == 200 and saved.json()["saved"] is True
    review = Review.objects.get()
    assert review.scores == {str(world["question"].id): 5}
    assert review.submitted_at is None and review.changed_at is not None

    assert _submit_page(client, world).status_code == 200  # submitted again ...
    refused = _score(client, world, 2)  # ... another tab still saves
    assert refused.status_code == 409
    assert "submitted" in refused.json()["error"] and "reopen" in refused.json()["error"]
    assert Review.objects.get().scores == {str(world["question"].id): 5}


def test_stale_tab_submit_after_resubmit_is_refused(client, world):
    """Submitting from a tab that never showed the newer version would clear Changed unseen."""
    client.force_login(world["user"])
    assert _score(client, world, 3).status_code == 200
    html = client.get(_url(world, "team")).content.decode()
    assert f'data-version="{world["first"].pk}"' in html
    newest = _resubmit(world, q_text="<p>Two</p>")

    stale = _post(client, world, "submit", {"version": world["first"].pk})

    assert stale.status_code == 409 and "newer version" in stale.json()["error"]
    review = Review.objects.get()
    assert review.submitted_at is None and review.reviewed_version == world["first"]
    assert f'data-version="{newest.pk}"' in client.get(_url(world, "team")).content.decode()
    assert _post(client, world, "submit", {"version": newest.pk}).status_code == 200
    assert Review.objects.get().reviewed_version == newest


def test_stale_tab_first_save_after_resubmit_is_refused(client, world):
    """The save that gives a review its version must not record a version the page never
    showed: nothing is created, the message says why; from the fresh page it works."""
    client.force_login(world["user"])
    assert f'data-version="{world["first"].pk}"' in client.get(_url(world, "team")).content.decode()
    newest = _resubmit(world, q_text="<p>Two</p>")

    stale = _score(client, world, 4, version=world["first"].pk)

    assert stale.status_code == 409 and "newer version" in stale.json()["error"]
    assert not Review.objects.exists()
    fresh = _score(client, world, 4, version=newest.pk)
    assert fresh.status_code == 200
    assert Review.objects.get().reviewed_version == newest


def test_stale_first_save_keeps_a_half_done_review_working(client, world):
    """A review that already has its version keeps taking saves from an old page, and keeps
    Changed (its version is not moved to the newest)."""
    review = _review(world)
    _resubmit(world, q_text="<p>Two</p>")
    client.force_login(world["user"])

    assert _score(client, world, 6, version=world["first"].pk).status_code == 200

    review.refresh_from_db()
    assert review.scores == {str(world["question"].id): 6}
    assert review.reviewed_version == world["first"]


def test_status_and_open_view_say_changed_like_my_reviews(client, world):
    from core.models import TournamentMembership
    from core.tests.factories import UserFactory

    _review(world, submitted_at=timezone.now())
    _resubmit(world, q_pick=["b"])
    slug = world["tournament"].slug
    client.force_login(world["user"])
    my_reviews = client.get(reverse("documents:my_reviews", kwargs={"slug": slug})).content.decode()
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
