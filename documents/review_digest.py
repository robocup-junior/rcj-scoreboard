"""The daily review digest: one message per reviewer at 23:59 tournament time, listing what teams
changed in the documents they review since their last digest, and that they have not looked at
since (the to-do list still says Changed).

Planned by the notifier pass like the schedule reminders (``core.notifications.passes``), but its
own planner: reviewers never opted in to schedule emails, so ``NotificationSettings.enabled``
does not apply (``OutboundEmail.Kind.REVIEW_DIGEST``).

Windows: a digest covers the changes after the previous digest's 23:59 up to its own 23:59, so
every change lands in exactly one digest whatever the timing of the pass (a change a second after
23:59 is in the next one, a pass hours late still sends only up to the latest 23:59, a day nobody
changed anything sends nothing and the next window just reaches further back). The end of a
window is read from the ``dedupe_key`` (reviewer and day) of the last digest, never from the mail's
``send_after``, which a retry moves. Only the latest 23:59 is planned, never a pile of older ones.
The unique ``dedupe_key`` makes a repeated pass add nothing."""

import datetime
import logging

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext, ngettext

from core.mail.language import reader_language
from core.models import OutboundEmail, Tournament, User, tournament_tz
from core.notifications.wording import fmt_when
from documents.models import Review, SubmissionVersion
from documents.review_todo import CHANGED, review_cards

logger = logging.getLogger(__name__)

DIGEST_TIME = datetime.time(23, 59)
KEY_PREFIX = "review-digest"


def digest_day(now, tz) -> datetime.date:
    """The local date of the latest 23:59 at or before ``now``."""
    local = now.astimezone(tz)
    day = local.date()
    return day if local.time() >= DIGEST_TIME else day - datetime.timedelta(days=1)


def _window_end(day, tz) -> datetime.datetime:
    return datetime.datetime.combine(day, DIGEST_TIME, tz)


def _key(tournament, user_id, day) -> str:
    return f"{KEY_PREFIX}:{tournament.pk}:{user_id}:{day}"


def _last_window_ends(tournament, tz) -> dict[int, datetime.datetime]:
    """``{reviewer pk: end of the window of their latest digest in this tournament}``."""
    last = {}
    keys = OutboundEmail.objects.filter(
        tournament=tournament,
        kind=OutboundEmail.Kind.REVIEW_DIGEST,
        dedupe_key__startswith=f"{KEY_PREFIX}:{tournament.pk}:",
    ).values_list("dedupe_key", flat=True)
    for key in keys:
        *_, user_id, day = key.split(":")
        end = _window_end(datetime.date.fromisoformat(day), tz)
        last[int(user_id)] = max(end, last.get(int(user_id), end))
    return last


def _changed_in_window(user, tournament, since, until):
    """``[(changed_at, team name, document name)]`` of ``user``'s reviews that a team changed
    after ``since`` (``None``: ever) up to ``until`` and that still wait for the reviewer (their
    to-do list says Changed), oldest first."""
    found = [
        (row.review.changed_at, row.team.name, card.document.name)
        for card in review_cards(user, tournament)
        for row in card.rows
        if row.state == CHANGED
        and row.review.changed_at
        and (since is None or row.review.changed_at > since)
        and row.review.changed_at <= until
    ]
    return sorted(found)


def _line(when, team, document, day, tz) -> str:
    """``Team · Document · 14:05 IST``; with the date when the change was not on the digest's day."""
    local = when.astimezone(tz)
    shown = f"{local:%H:%M %Z}" if local.date() == day else fmt_when(when, tz)
    return f"{team} · {document} · {shown}"


def _texts(tournament, changed, day, tz) -> dict:
    subject = ngettext(
        "%(count)s document you review changed: %(tournament)s",
        "%(count)s documents you review changed: %(tournament)s",
        len(changed),
    )
    return {
        "subject": subject % {"count": len(changed), "tournament": tournament.name},
        "heading": gettext("Newer versions handed in up to %(when)s")
        % {"when": fmt_when(_window_end(day, tz), tz)},
        "lines": [_line(when, team, document, day, tz) for when, team, document in changed],
        "link_label": gettext("Open My reviews"),
        "why": gettext("you review documents in this tournament"),
    }


def _digests(tournament, now) -> list[OutboundEmail]:
    """The digests due for ``tournament`` at ``now``, unsaved: one per reviewer with a change
    since their last digest that they have not looked at."""
    tz = tournament_tz(tournament)
    day = digest_day(now, tz)
    until = _window_end(day, tz)
    last = _last_window_ends(tournament, tz)
    rows = list(
        Review.objects.filter(
            submission__team__league__tournament=tournament, changed_at__lte=until
        ).values_list("reviewer_id", "changed_at", "submission_id", "reviewed_version_id")
    )
    newest_version = {}  # submission pk -> its newest version (Meta ordering: newest first)
    for submission_id, version_id in SubmissionVersion.objects.filter(
        submission_id__in={row[2] for row in rows}
    ).values_list("submission_id", "pk"):
        newest_version.setdefault(submission_id, version_id)
    # Reviewers with a change after their last digest that they have not looked at since (the
    # review is not on the newest version): only those are worked out on every pass.
    newest = {}  # reviewer pk -> their latest such change
    for reviewer_id, when, submission_id, reviewed in rows:
        if reviewed is not None and reviewed != newest_version.get(submission_id):
            newest[reviewer_id] = max(when, newest.get(reviewer_id, when))
    due = [uid for uid, when in newest.items() if last.get(uid) is None or when > last[uid]]
    digests = []
    for user in User.objects.filter(pk__in=due, is_active=True).exclude(email="").order_by("pk"):
        changed = _changed_in_window(user, tournament, last.get(user.pk), until)
        if not changed:
            continue
        language = reader_language(tournament, user)
        with translation.override(language):
            texts = _texts(tournament, changed, day, tz)
        digests.append(
            OutboundEmail(
                tournament=tournament,
                to_email=user.email,
                kind=OutboundEmail.Kind.REVIEW_DIGEST,
                types=[OutboundEmail.Kind.REVIEW_DIGEST],
                subject=texts.pop("subject")[:255],
                payload={
                    **texts,
                    "language": language,
                    "link_path": reverse("documents:my_reviews", kwargs={"slug": tournament.slug}),
                },
                send_after=now,
                dedupe_key=_key(tournament, user.pk, day),
            )
        )
    return digests


def _plan_tournament(tournament, now) -> int:
    queued = 0
    for digest in _digests(tournament, now):
        try:
            with transaction.atomic():
                digest.save()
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


def preview_review_digest(now=None) -> tuple[list[OutboundEmail], str]:
    """The dry run's view of :func:`plan_review_digest`: the digests it would queue now,
    unsaved, without the ones already queued; writes nothing."""
    from core.notifications.planner import _fresh_deliveries

    now = now or timezone.now()
    wanted: list[OutboundEmail] = []
    failed: list[str] = []
    for tournament in Tournament.objects.filter(is_archived=False):
        try:
            wanted.extend(_digests(tournament, now))
        except Exception:
            logger.exception("Previewing the review digest for %s failed", tournament.slug)
            failed.append(tournament.slug)
    error = "review digest failed for: " + ", ".join(failed) if failed else ""
    return _fresh_deliveries(wanted), error


def register() -> None:
    from core.notifications.passes import register_planner

    register_planner(plan_review_digest, preview=preview_review_digest)
