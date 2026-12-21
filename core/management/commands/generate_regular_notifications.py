"""The timed work of the volunteer application flow, for every live tournament:

- accept each Held application whose hold ran out into the approval that started it, give the
  roles picked with that approval, and queue their mail;
- make final each change of a confirmed bed that waited its hold hours, and queue its
  accommodation mail (``core.people.accommodation_change``);
- queue the pending digest to the approvers, once per day of the tournament;
- queue the reminder for each draft that is due;
- unassign each enquiry whose reply is overdue (``core.enquiries.overdue``).

It sends nothing: ``send_due_notifications`` sends what it queues, so schedule both, each as its
own job: a failure here never holds back the sending. A tournament whose pass fails is logged
with its id and left for the next run; the other tournaments still get theirs, and the command
still ends with success. Safe to run again, and from several places at once: each tournament is
handled under its row lock, and each mail is queued once.

    python manage.py generate_regular_notifications
"""

import argparse
import logging

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.archive import TournamentArchived, lock_tournament
from core.enquiries.overdue import release_overdue_assignments
from core.mail.volunteer_texts import acceptance_mails, queue
from core.models import NotifierStatus, Tournament
from core.models.hours import tournament_tz
from core.people.accommodation_change import settle_changes
from core.people.approval import expire_holds
from core.people.approvers import queue_pending_digest
from core.people.drafts import remind_due_drafts

logger = logging.getLogger(__name__)


def run_timed_work(tournament, now) -> None:
    """One pass over ``tournament`` (locked by the caller) as of ``now``. Holds expire first, so
    the digest no longer counts them. The digest day is stamped only when a digest was queued,
    so the activity log records only days one went out, and an application that arrives later
    on a quiet day still gets one."""
    for outcome in expire_holds(tournament, now):
        for n, mail in enumerate(acceptance_mails(outcome.person, outcome.newly)):
            mail.dedupe_key = f"hold-expired:{outcome.decision.pk}:{n}"
            queue(mail)
    settle_changes(tournament, now)
    today = timezone.localdate(now, timezone=tournament_tz(tournament))
    if tournament.pending_digest_sent_on != today and queue_pending_digest(tournament, now):
        tournament.pending_digest_sent_on = today
        tournament.save(update_fields=["pending_digest_sent_on"])
    remind_due_drafts(tournament, now)
    release_overdue_assignments(tournament, now)


class Command(BaseCommand):
    help = (
        "Expire application holds and waiting bed changes, queue the timed volunteer mail and "
        "unassign overdue enquiries (idempotent)."
    )

    def add_arguments(self, parser):
        # "Run now" on the Sending messages page: not the scheduler's own run.
        parser.add_argument("--manual", action="store_true", help=argparse.SUPPRESS)

    def handle(self, *args, **options):
        now = timezone.now()
        live = Tournament.objects.filter(is_archived=False).order_by("pk")
        failed = []
        for tournament_id in live.values_list("pk", flat=True):
            try:
                with transaction.atomic():
                    run_timed_work(lock_tournament(tournament_id), now)
            except TournamentArchived:
                continue  # archived since the list was read: read-only
            except Exception:
                # Rolled back; one tournament's broken data must not stop the others' holds
                # and mail.
                logger.exception("Timed volunteer work failed for tournament %s", tournament_id)
                failed.append(str(tournament_id))
        if not options["manual"]:  # the scheduler's healthcheck reads this
            NotifierStatus.objects.update_or_create(
                pk=1, defaults={"timed_work_at": timezone.now()}
            )
        if failed:  # Run now on the Sending messages page shows this as a problem
            self.stderr.write(f"Failed for tournament(s) {', '.join(failed)}; see the server log.")
