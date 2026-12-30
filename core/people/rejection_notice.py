"""The "Not accepted" mail a decision leaves: open until an organizer sends it or reopens the
application.

The state is ``ApplicationDecision.notice_state``. ``core.mail.volunteer_texts`` builds and sends
the mail; every change of the state after the veto is here.
"""

import logging
from functools import partial

from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone

from core.mail.language import reader_language
from core.mail.volunteer_texts import Purpose, chat_note, compose, send_now
from core.people.approval_models import ApplicationDecision

logger = logging.getLogger(__name__)

NoticeState = ApplicationDecision.NoticeState
#: A rejection notice nobody has sent yet.
OPEN_NOTICES = (NoticeState.PENDING, NoticeState.SKIPPED)


class NoticeNotSent(Exception):
    """A rejection notice did not go out: it stays open, to be sent again."""


def open_rejection_notices(tournament):
    """The vetoes whose rejection notice nobody has sent: skipped ones first, then pending,
    oldest first."""
    return (
        ApplicationDecision.objects.filter(
            person__tournament=tournament, notice_state__in=OPEN_NOTICES
        )
        .select_related("person__user")
        .annotate(
            skipped_first=Case(
                When(notice_state=NoticeState.SKIPPED, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("skipped_first", "id")
    )


def lock_rejection_notices_for_archive(tournament):
    """Wait for sends in progress and hold off new ones until the archive commits."""
    notices = open_rejection_notices(tournament).order_by("pk").select_for_update(of=("self",))
    for _ in notices.values_list("pk", flat=True).iterator():
        pass


def _move_notice(decision, states, **changes) -> bool:
    """Change ``decision``'s notice if it is in one of ``states``, under a row lock: of two
    approvers acting at once only one succeeds. Saved, so the change log records it."""
    with transaction.atomic():
        row = (
            ApplicationDecision.objects.select_for_update()
            .filter(pk=decision.pk, notice_state__in=states)
            .first()
        )
        if row is None:
            return False
        for field, value in changes.items():
            setattr(row, field, value)
        row.save(update_fields=list(changes))
    return True


def send_rejection_notice(decision, subject: str, body: str, by) -> bool:
    """Send ``decision``'s rejection with the organizer's ``subject`` and ``body``. The notice
    is marked sent only once the mail went out, under a row lock: of two approvers sending at
    once only one mail goes out. False when the notice is no longer open: sent already, or
    cancelled by a lifted veto, or archived. :class:`NoticeNotSent` on delivery failure: the notice
    stays open and the failed mail stays in the record. ``by`` is logged, as the mail row has
    no sender."""
    person = decision.person
    with transaction.atomic():
        row = (
            ApplicationDecision.objects.select_for_update()
            .filter(pk=decision.pk, notice_state__in=OPEN_NOTICES)
            .first()
        )
        if row is None:
            return False
        # Read after acquiring the notice lock: an archive may have committed while we waited.
        tournament = person.tournament
        tournament.refresh_from_db(fields=["is_archived"])
        if tournament.is_archived:
            return False
        sent = send_now(
            compose(
                person.tournament,
                Purpose.REJECTED,
                reader=person,
                subject=subject,
                html=body,
                language=reader_language(person.tournament, person),
                applicant=person,
                chat_note=partial(chat_note, person.tournament),
            )
        )
        if sent:
            row.notice_state = NoticeState.SENT
            row.notice_sent_at = timezone.now()
            row.save(update_fields=["notice_state", "notice_sent_at"])
    if not sent:
        logger.warning("Rejection notice for person %s by user %s did not go out", person.pk, by.pk)
        raise NoticeNotSent(person.pk)
    logger.info("Rejection notice for person %s sent by user %s", person.pk, by.pk)
    return True


def skip_rejection_notice(decision, by, *, note: str = "", asked=None) -> bool:
    """Leave ``decision``'s rejection unsent, as the organizer chose; it stays in
    :func:`open_rejection_notices` and can still be sent. ``note`` says why and ``asked`` is
    the approver asked to look; the to-do shows both. Skipping a skipped notice again replaces
    them. False when it was no longer open."""
    skipped = _move_notice(
        decision,
        OPEN_NOTICES,
        notice_state=NoticeState.SKIPPED,
        skip_note=note,
        skip_asked=asked,
        skipped_by=by,
    )
    if skipped:
        logger.info("Rejection notice for person %s skipped by user %s", decision.person_id, by.pk)
    return skipped


def cancel_open_notices(person) -> None:
    """Cancel the rejection notices of ``person`` nobody has sent yet, as they are no longer
    rejected. Saved one by one, so the change log records each. Row-locked: a notice being
    sent (:func:`send_rejection_notice`) is waited for, and once its mail went out it is no
    longer open and stays sent."""
    notices = person.application_decisions.select_for_update()
    for decision in notices.filter(notice_state__in=OPEN_NOTICES):
        decision.notice_state = NoticeState.CANCELLED
        decision.save(update_fields=["notice_state"])
