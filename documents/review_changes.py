"""What a team's newer version does to the reviews on it.

``changed_block_ids`` says which document sections differ between the version a reviewer worked
on and the newest one (shown as "Changed" on the review page; there is no diff of the answers).
``reopen_reviews`` is called by ``documents.submit.submit`` when a new version was recorded:
every review of the hand-in goes back to the reviewer with its scores and comments, and says
when (``changed_at``, which the daily digest reads)."""

from django.db import transaction
from django.utils import timezone

from documents.blocks import is_empty_answer
from documents.models import Review, Reviewer


def _file_name(version, question_id):
    kept = version.file_for(question_id)
    return kept["name"] if kept else None


def _answer(version, question_id):
    """The answer to a question with every empty form (missing, ``None``, ``""``, blank text,
    ``[]``) as ``None``: a question the team cleared or never filled is not a change. A scale
    answer of 0 is an answer."""
    value = version.answers.get(question_id)
    if isinstance(value, str):
        value = value.strip()
    return None if is_empty_answer(value) else value


def changed_block_ids(config, old_version, new_version) -> set[str]:
    """The ``block_id`` of every document block of ``config`` with a question whose answer, or
    uploaded file name, differs between the two versions. The explanation texts have no answer,
    and an empty answer is the same whichever way it is stored. Without an ``old_version``
    nothing is a change."""
    if old_version is None:
        return set()
    changed = set()
    for block in config.blocks or []:
        for question in block.get("questions", []):
            if question["type"] == "explanationOnly":
                continue
            qid = question["question_id"]
            if _answer(old_version, qid) != _answer(new_version, qid) or _file_name(
                old_version, qid
            ) != _file_name(new_version, qid):
                changed.add(block["block_id"])
                break
    return changed


#: The fields ``reopen`` sets (the caller saves them).
REOPEN_FIELDS = ("submitted_at", "reopened_at", "reopen_requested_at")


def reopen(review, now) -> None:
    """Hand a submitted ``review`` back in memory: not submitted, ``reopened_at`` set and a
    pending ask to reopen answered. The caller saves ``REOPEN_FIELDS``."""
    review.submitted_at = None
    review.reopened_at = now
    review.reopen_requested_at = None


def reopen_reviews(submission, version, *, now=None, reviewer_ids=None) -> int:
    """Hand the reviews of ``submission`` back after ``version`` was recorded: every review of a
    reviewer who still holds a ``Reviewer`` row of the league, covers the team and has not
    declared a conflict with it, gets ``changed_at``; a submitted one also goes back to in progress
    (``submitted_at`` empty, ``reopened_at`` set). Scores, comments and ``reviewed_version`` stay:
    the reviewer submits again against the newest version. ``reviewer_ids`` narrows it to those
    reviewers. Returns the number of reviews touched."""
    now = now or timezone.now()
    holders = Reviewer.objects.filter(league_id=submission.document.league_id).values("user_id")
    touched = 0
    with transaction.atomic():
        # One by one, under the row lock a reviewer's own save takes, so the change is logged.
        reviews = (
            Review.objects.select_for_update()
            .filter(
                submission=submission,
                reviewer_id__in=holders,
                conflict_declared_at__isnull=True,
                unassigned_at__isnull=True,
            )
            .exclude(reviewed_version=version)
        )
        if reviewer_ids is not None:
            reviews = reviews.filter(reviewer_id__in=reviewer_ids)
        for review in reviews:
            review.changed_at = now
            if review.submitted_at:
                reopen(review, now)
            review.save(update_fields=["changed_at", *REOPEN_FIELDS, "updated_at"])
            touched += 1
    return touched


def reopen_returned(reviews) -> int:
    """Reviews that just came back to their reviewer (a conflict cleared, the reviewer assigned
    to the team again, the reviewer role granted again): one made on an older version than the
    team's newest is reopened as a resubmission would have, so the to-do never says Changed
    while the form is locked. Call it after the review counts again."""
    touched = 0
    for review in reviews:
        newest = review.submission.submitted_version()
        if newest is not None and review.reviewed_version_id not in (None, newest.pk):
            touched += reopen_reviews(review.submission, newest, reviewer_ids=[review.reviewer_id])
    return touched
