"""A team's newer version reopens the reviews on it: scores and comments are kept, the changed
document sections are marked "Changed" (no diff), My reviews says Changed until the reviewer
submits again, and a page left open across the resubmission is not silently overwritten."""

import json
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.models import (
    Document,
    Review,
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
