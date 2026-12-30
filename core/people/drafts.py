"""Application drafts (issue #686, shape 6): what a volunteer typed but has not sent, and the
reminder to finish it.

A draft is no ``Person``: no list, count or export of volunteers can pick one up. Sending the
application deletes it. The reminders are queued; the notifier sends them, and the outbox row
is the record of each one. None goes out once the applications have closed
(:func:`core.people.applications.applications_closed`).
"""

import logging
from datetime import timedelta
from functools import partial

from django.db.models import Q
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext

from core.mail.volunteer_texts import Purpose, queue, volunteer_mail
from core.models.hours import tournament_tz
from core.people.applications import applications_closed
from core.people.approval_models import ApplicationDraft

logger = logging.getLogger(__name__)


def _closes(tournament) -> str:
    """The last day to apply, while it has not passed."""
    day = tournament.volunteer_applications_close_on
    if day is None or applications_closed(tournament):
        return ""
    return gettext("Applications close on %(day)s.") % {"day": date_format(day, "DATE_FORMAT")}


def draft_for(tournament, user) -> ApplicationDraft | None:
    """The volunteer's saved draft for ``tournament``, if any."""
    return ApplicationDraft.objects.filter(tournament=tournament, user=user).first()


def save_draft(tournament, user, data: dict) -> None:
    """Keep ``data`` as the volunteer's draft for ``tournament``, replacing any earlier one."""
    ApplicationDraft.objects.update_or_create(
        tournament=tournament, user=user, defaults={"data": data}
    )


def delete_draft(tournament, user) -> None:
    """Drop the volunteer's draft for ``tournament``: their application is sent."""
    ApplicationDraft.objects.filter(tournament=tournament, user=user).delete()


def unsent_drafts(tournament):
    """The drafts of ``tournament`` somebody can still finish: of an account that can sign in
    and has no application or other record here (an organizer may have added them since)."""
    return ApplicationDraft.objects.filter(tournament=tournament, user__is_active=True).exclude(
        user__person_records__tournament=tournament
    )


def remind_due_drafts(tournament, now) -> int:
    """Queue ``draft_reminder`` for each unsent draft of ``tournament`` that is due: untouched
    for the tournament's reminder days, and not reminded within them. Nothing without reminder
    days. Returns how many were queued."""
    days = tournament.draft_reminder_days
    if days is None:
        return 0
    cutoff = now - timedelta(days=days)
    due = unsent_drafts(tournament).filter(
        Q(last_reminded_at=None) | Q(last_reminded_at__lte=cutoff), updated_at__lte=cutoff
    )
    return _remind(tournament, due, now)


def remind_drafts(tournament, by, *, only=None) -> int:
    """Queue ``draft_reminder`` for every unsent draft of ``tournament`` at once (or just the
    draft with the id ``only``), as ``by`` asked with the button. Returns how many were queued:
    a draft reminded earlier the same day gets no second one."""
    drafts = unsent_drafts(tournament)
    if only is not None:
        drafts = drafts.filter(pk=only)
    queued = _remind(tournament, drafts, timezone.now(), by=by)
    logger.info(
        "draft_reminders_requested",
        extra={"tournament": tournament.slug, "by": by.pk, "queued": queued},
    )
    return queued


def _remind(tournament, drafts, now, *, by=None) -> int:
    """Queue one reminder per draft of ``drafts`` and note when and who asked (``by``: nobody
    for the timed one). One per draft and day of the tournament, however often this runs; none
    after the applications closed."""
    if applications_closed(tournament, now):
        return 0
    day = timezone.localdate(now, timezone=tournament_tz(tournament)).isoformat()
    queued = 0
    for draft in drafts.select_related("user").order_by("pk"):
        if queue(
            volunteer_mail(
                tournament,
                Purpose.DRAFT_REMINDER,
                reader=draft.user,
                applicant=draft.user,
                dedupe_key=f"draft-reminder:{draft.pk}:{day}",
                due_date=partial(_closes, tournament),
            )
        ):
            # Saved, so the change log has it. "Last saved" stays the volunteer's own: the next
            # timed reminder waits the full days from this one (``remind_due_drafts``).
            draft.last_reminded_at = now
            draft.last_reminded_by = by
            draft.save(update_fields=["last_reminded_at", "last_reminded_by"])
            queued += 1
    return queued
