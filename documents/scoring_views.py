"""Shared draft-scoring, submission, conflict, and reopen helpers/mixins for document reviews
and interview scoring."""

from __future__ import annotations

import json

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.archive import locks_tournament
from core.concurrency import FORM_STALE, field_tokens, token_matches
from documents.review_changes import REOPEN_FIELDS, reopen
from documents.review_todo import neighbours, next_unfinished
from documents.scoring import allowed_scores

COMMENT_MAX_LENGTH = 5000
REASON_MAX_LENGTH = 300


class ReviewRejected(Exception):
    """A review or score save the server refuses; the message is shown to the reviewer."""


def review_revisions(review):
    """The review and interview score forms autosave each field independently."""
    return field_tokens(
        review,
        {
            **{f"q:{key}": value for key, value in review.scores.items()},
            **{f"c:{key}": value for key, value in review.comments.items()},
        },
    )


def draft_changed():
    transaction.set_rollback(True)  # discard a review/score created by this request
    return JsonResponse({"error": FORM_STALE}, status=409)


def save_review_item(review, rows, allowed_block_ids, kind, key, value) -> None:
    """Apply one change to ``review`` in memory (the caller saves): ``kind="score"`` sets or, for
    an empty ``value``, removes the score of question ``key``; ``kind="comment"`` does the same
    for the comment of rubric section ``key`` (or ``"overall"``)."""
    if kind == "score":
        question = next(
            (row["question"] for row in rows if str(row["question"].id) == str(key)),
            None,
        )
        if question is None:
            raise ReviewRejected(_("This is not a question you review."))
        if value is None or (isinstance(value, str) and not value.strip()):
            review.scores.pop(str(question.id), None)
            return
        if isinstance(value, bool) or not (
            isinstance(value, int)
            or (isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) < 10)
        ):
            raise ReviewRejected(_("Score must be a whole number."))
        points = int(value)
        allowed = allowed_scores(question)
        if points not in allowed:
            raise ReviewRejected(
                _("Score must be between %(least)s and %(most)s.")
                % {"least": allowed[0], "most": allowed[-1]}
            )
        review.scores[str(question.id)] = points
    elif kind == "comment":
        if key != "overall" and not (str(key).isdecimal() and int(key) in allowed_block_ids):
            raise ReviewRejected(_("This is not a section you review."))
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ReviewRejected(_("A comment is text."))
        if len(value) > COMMENT_MAX_LENGTH:
            raise ReviewRejected(
                _("A comment can be at most %(limit)s characters.") % {"limit": COMMENT_MAX_LENGTH}
            )
        if value.strip():
            review.comments[str(key)] = value
        else:
            review.comments.pop(str(key), None)
    else:
        raise ReviewRejected(_("Unknown kind of change."))


def save_draft_item(request, body, review, rows, allowed_block_ids):
    """Compare just the edited field under the caller's row lock. On first save a
    review is new and has no saved values, so every field starts with an empty token."""
    kind, key = body.get("kind"), str(body.get("key", ""))
    field = ("q:" if kind == "score" else "c:") + key
    before = review_revisions(review).get(field, "")
    save_review_item(review, rows, allowed_block_ids, kind, key, body.get("value"))
    after = review_revisions(review).get(field, "")
    # Accept a retry whose response was lost when the saved value already matches.
    if (
        ("revision" in body or "X-CSRFToken" in request.headers)
        and before != after
        and not token_matches(before, body.get("revision"))
    ):
        return draft_changed()
    review.save()
    scored = sum(1 for row in rows if str(row["question"].id) in review.scores)
    return JsonResponse({"saved": True, "scored": scored, "total": len(rows), "revision": after})


def draft_is_current(request, review, body):
    """Submit only the scores and comments this page saw, including its own saves."""
    if "revisions" not in body and "X-CSRFToken" not in request.headers:
        return True  # direct callers without a rendered page
    return body.get("revisions") == review_revisions(review)


def missing_required(review, rows) -> list[dict]:
    """The required questions of ``rows`` that ``review`` has no score for."""
    return [
        {
            "question_id": str(row["question"].id),
            "title": row["question"].title,
            "block_title": row["block"].title,
        }
        for row in rows
        if row["question"].required and str(row["question"].id) not in review.scores
    ]


def scoring_form_context(todo, team_pk: int, rows: list[dict], record) -> dict:
    """Shared navigation, question-score progress, and revision tokens for scoring forms."""
    before, after = neighbours(todo, team_pk)
    unfinished = next_unfinished(todo, after_team_id=team_pk)
    questions = [{**row, "value": record.scores.get(str(row["question"].id), "")} for row in rows]
    return {
        "review": record,
        "review_revisions": review_revisions(record),
        "questions": questions,
        "scored": sum(1 for row in questions if row["value"] != ""),
        "total_questions": len(questions),
        "prev_url": before.url if before else None,
        "next_url": after.url if after else None,
        "next_unfinished_url": unfinished.url if unfinished else None,
    }


def reopen_record(record, now=None) -> None:
    """Reset submission fields on a review/score and persist."""
    reopen(record, now or timezone.now())
    record.save(update_fields=[*REOPEN_FIELDS, "updated_at"])


def clear_conflict_record(record) -> None:
    """Clear declared conflict fields on a review/score and persist."""
    record.conflict_declared_at = None
    record.conflict_reason = ""
    record.save(update_fields=["conflict_declared_at", "conflict_reason", "updated_at"])


def json_object_body(request, *, default_empty: bool = False) -> dict | None:
    """Parse ``request.body`` as a JSON dict, returning ``None`` if malformed or not a dict."""
    raw = (request.body or b"{}") if default_empty else request.body
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


class DeclareConflictMixin:
    """Shared POST flow for a reviewer/interviewer declaring a conflict with a team."""

    http_method_names = ["post"]
    REASON_MAX_LENGTH = REASON_MAX_LENGTH

    @locks_tournament
    def post(self, request, *args, **kwargs):
        team, record_loader = self.check_conflict_target(request)
        reason = request.POST.get("reason", "").strip()
        if not reason or len(reason) > self.REASON_MAX_LENGTH:
            messages.error(
                request,
                _("Say why in at most %(limit)s characters.") % {"limit": self.REASON_MAX_LENGTH},
            )
            return redirect(self.form_url(team))
        record, _created = record_loader()
        if not record.conflict_declared_at:
            record.conflict_declared_at = timezone.now()
            record.conflict_reason = reason
            record.save(update_fields=["conflict_declared_at", "conflict_reason", "updated_at"])
        messages.success(
            request,
            _("Conflict declared. %(team)s is off your list.") % {"team": team.name},
        )
        return redirect(self.todo_list_url())


#: What a reviewer reads who asks to reopen something not submitted, by ``record_noun``.
_NOT_SUBMITTED = {
    "review": gettext_lazy("Only a submitted review can be reopened."),
    "score": gettext_lazy("Only a submitted score can be reopened."),
}


class AskReopenMixin:
    """Shared POST flow for asking organizers to reopen a submitted review or interview score."""

    http_method_names = ["post"]
    record_noun = "review"  # a key of _NOT_SUBMITTED

    @locks_tournament
    def post(self, request, *args, **kwargs):
        team, record_loader = self.check_reopen_target(request)
        back = redirect(self.form_url(team))
        record = record_loader()
        if record is None or not record.submitted_at:
            messages.info(request, _NOT_SUBMITTED[self.record_noun])
            return back
        if record.reopen_requested_at is None:
            record.reopen_requested_at = timezone.now()
            record.save(update_fields=["reopen_requested_at", "updated_at"])
            self.notify_reopen_request(record, team)
        messages.success(request, _("Organizers were told."))
        return back


def send_reopened(request, review, team, config, review_url) -> bool:
    """Tell the reviewer their review of ``team`` was reopened (returns whether mail went out).
    The mail is in English: the organizer who reopens it is not the one who reads it."""
    import logging
    import smtplib

    from django.conf import settings
    from django.core.mail import send_mail

    log = logging.getLogger(__name__)
    if settings.MAIL_TEST_MODE:
        log.info("Test mode: no reopen mail to %s", review.reviewer.email)  # not translated
        return False
    link = request.build_absolute_uri(review_url)
    try:
        send_mail(
            subject=f"Your review of {team.name} was reopened",  # not translated
            message=(
                f"Your review of {team.name} ({config.name}) was reopened. "
                f"You can change it and submit again.\n\n{link}\n"  # not translated
            ),
            from_email=None,
            recipient_list=[review.reviewer.email],
            fail_silently=False,
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        log.warning("send_mail failed for a reopened review: %s", exc)
        return False
    return True


def docs_managers(league, cap=None):
    """Active users who set up this league's documents (or hold ``cap`` in its sport)."""
    from core.models import TournamentMembership, User
    from core.people.service import held_permissions
    from core.roles import ROLES, Cap

    cap = cap or Cap.DOCS_CONFIGURE
    roles = [
        key for key, role in ROLES.items() if role.sport == league.league_type and cap in role.caps
    ]
    host_ids = TournamentMembership.objects.filter(
        tournament=league.tournament, role=TournamentMembership.Role.HOST
    ).values_list("user_id", flat=True)
    grant_ids = held_permissions(
        person__tournament=league.tournament, role__permission__in=roles
    ).values_list("person__user_id", flat=True)
    return User.objects.filter(is_active=True, pk__in=[*host_ids, *grant_ids])


def notify_reopen_request(review, team, config) -> None:
    """Toast every organizer of the league's documents that the reviewer asks to reopen. The text
    is stored, and compared with the ones still waiting, so it stays English."""
    from core.models import PendingToast

    text = f"{review.reviewer.email} asks to reopen their review of {team.name} ({config.name})."
    managers = docs_managers(config.league)
    waiting = set(
        PendingToast.objects.filter(
            recipient__in=managers, text=text, delivered_at__isnull=True
        ).values_list("recipient_id", flat=True)
    )
    PendingToast.objects.bulk_create(
        PendingToast(recipient=user, level=PendingToast.Level.INFO, text=text)
        for user in managers
        if user.pk not in waiting
    )
