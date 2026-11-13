"""What a team's newer version does to the reviews on it.

``changed_block_ids`` says which document sections differ between the version a reviewer worked
on and the newest one (shown as "Changed" on the review page; there is no diff of the answers).
``reopen_reviews`` is called by ``documents.submit.submit`` when a new version was recorded:
every review of the hand-in goes back to the reviewer with its scores and comments, and says
when (``changed_at``, which the daily digest reads)."""

from django.db import transaction
from django.utils import timezone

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
    return None if value in (None, "", [], {}) else value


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


def reopen_reviews(submission, version, *, now=None) -> int:
    """Hand the reviews of ``submission`` back after ``version`` was recorded: every review of a
    reviewer who still holds a ``Reviewer`` row of the league, and has not declared a conflict
    with the team, gets ``changed_at``; a submitted one also goes back to in progress
    (``submitted_at`` empty, ``reopened_at`` set). Scores, comments and ``reviewed_version`` stay:
    the reviewer submits again against the newest version. Returns the number of reviews
    touched."""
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
            )
            .exclude(reviewed_version=version)
        )
        for review in reviews:
            review.changed_at = now
            if review.submitted_at:
                review.submitted_at = None
                review.reopened_at = now
            review.save(update_fields=["changed_at", "submitted_at", "reopened_at", "updated_at"])
            touched += 1
    return touched
