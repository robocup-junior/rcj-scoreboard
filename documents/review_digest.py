"""The daily review digest: one message per reviewer at 23:59 tournament time, only when a team
changed what they review that day (``Review.changed_at``) and they have not looked at it since.

Planned by the notifier pass like the schedule reminders (``core.notifications.passes``), but its
own planner: reviewers never opted in to schedule emails, so ``NotificationSettings.enabled``
does not apply (``OutboundEmail.Kind.REVIEW_DIGEST``). Only the most recent 23:59 counts, so a
late pass sends that day's digest, never a pile of older ones. ``dedupe_key`` (reviewer and day)
makes a repeated pass add nothing."""

import datetime
import logging

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import OutboundEmail, Tournament, User, tournament_tz
from documents.models import Review
from documents.review_todo import CHANGED, review_cards

logger = logging.getLogger(__name__)

DIGEST_TIME = datetime.time(23, 59)


def digest_day(now, tz) -> datetime.date:
    """The local date of the latest 23:59 at or before ``now``."""
    local = now.astimezone(tz)
    day = local.date()
    return day if local.time() >= DIGEST_TIME else day - datetime.timedelta(days=1)


def _day_bounds(day, tz):
    start = datetime.datetime.combine(day, datetime.time.min, tz)
    return start, datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time.min, tz)


def _changed_that_day(user, tournament, start, end):
    """``[(changed_at, team name, document name)]`` of ``user``'s reviews that a team changed in
    ``[start, end)`` and that still wait for the reviewer (their to-do list says Changed), oldest
    first."""
    found = [
        (row.review.changed_at, row.team.name, card.document.name)
        for card in review_cards(user, tournament)
        for row in card.rows
        if row.state == CHANGED and row.review.changed_at and start <= row.review.changed_at < end
    ]
    return sorted(found)


def _plan_tournament(tournament, now) -> int:
    tz = tournament_tz(tournament)
    day = digest_day(now, tz)
    start, end = _day_bounds(day, tz)
    reviewers = (
        Review.objects.filter(
            submission__team__league__tournament=tournament,
            changed_at__gte=start,
            changed_at__lt=end,
        )
        .values_list("reviewer_id", flat=True)
        .distinct()
    )
    queued = 0
    for user in (
        User.objects.filter(pk__in=reviewers, is_active=True).exclude(email="").order_by("pk")
    ):
        key = f"review-digest:{tournament.pk}:{user.pk}:{day}"
        if OutboundEmail.objects.filter(dedupe_key=key).exists():
            continue
        changed = _changed_that_day(user, tournament, start, end)
        if not changed:
            continue
        lines = [
            f"{team} · {document} · {when.astimezone(tz):%H:%M}" for when, team, document in changed
        ]
        plural = "s" if len(lines) != 1 else ""
        try:
            with transaction.atomic():
                OutboundEmail.objects.create(
                    tournament=tournament,
                    to_email=user.email,
                    kind=OutboundEmail.Kind.REVIEW_DIGEST,
                    types=[OutboundEmail.Kind.REVIEW_DIGEST],
                    subject=f"{len(lines)} document{plural} you review changed: {tournament.name}"[
                        :255
                    ],
                    payload={
                        "heading": f"Newer versions handed in on {day:%a %d %b}",
                        "lines": lines,
                        "link_path": reverse(
                            "documents:my_reviews", kwargs={"slug": tournament.slug}
                        ),
                        "link_label": "Open My reviews",
                        "why": "you review documents in this tournament",
                    },
                    send_after=now,
                    dedupe_key=key,
                )
        except IntegrityError:  # a racing pass planned it first
            continue
        queued += 1
    return queued


def plan_review_digest(now=None) -> int:
    """The notifier pass's planner: queue the digest of the most recent 23:59 for every reviewer
    of every unarchived tournament. Returns the number of rows queued."""
    from core.notifications.planner import PlanningFailed

    now = now or timezone.now()
    queued = 0
    failed: list[str] = []
    for tournament in Tournament.objects.filter(is_archived=False):
        try:
            queued += _plan_tournament(tournament, now)
        except Exception:
            # One broken tournament must not stop the others: go on, report at the end.
            logger.exception("Planning the review digest for %s failed", tournament.slug)
            failed.append(tournament.slug)
    if failed:
        raise PlanningFailed("review digest failed for: " + ", ".join(failed))
    return queued


def register() -> None:
    from core.notifications.passes import register_planner

    register_planner(plan_review_digest)
