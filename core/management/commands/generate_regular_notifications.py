"""The timed work of the volunteer application flow, for every live tournament:

- accept each Held application whose hold ran out into the approval that started it, give the
  roles picked with that approval, and queue their mail;
- make final each change of a confirmed bed that waited its hold hours, and queue its
  accommodation mail (``core.people.accommodation_change``);
- queue the pending digest to the approvers, once per day of the tournament;
- queue the reminder for each draft that is due;
- unassign each enquiry whose reply is overdue (``core.enquiries.overdue``).

First it deletes the applications whose address nobody confirmed in time
(``core.people.unconfirmed``), on the whole site; a failure there holds back nothing else either.

It sends nothing: ``send_due_notifications`` sends what it queues, so schedule both, each as its
own job: a failure here never holds back the sending. Each step of a tournament is saved on
its own: one that fails is logged and left for the next run, the other steps and tournaments
still go through, and the command still ends with success. A tournament's failed runs in a row
are counted (``core.TimedWorkStreak``) for the site admins' start page; a run where every step
worked ends the count. Safe to run again, and from several places at once: each step runs under
the tournament's row lock, and each mail is queued once.

    python manage.py generate_regular_notifications
"""

import argparse
import logging

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.archive import TournamentArchived, lock_tournament
from core.enquiries.overdue import release_overdue_assignments
from core.mail.volunteer_texts import acceptance_mails, queue
from core.models import NotifierStatus, TimedWorkStreak, Tournament
from core.models.hours import tournament_tz
from core.people.accommodation_change import settle_changes
from core.people.approval import expire_holds
from core.people.approvers import queue_pending_digest
from core.people.drafts import remind_due_drafts
from core.people.unconfirmed import delete_expired

logger = logging.getLogger(__name__)


def _expire_holds(tournament, now) -> None:
    for outcome in expire_holds(tournament, now):
        for n, mail in enumerate(acceptance_mails(outcome.person, outcome.newly)):
            mail.dedupe_key = f"hold-expired:{outcome.decision.pk}:{n}"
            queue(mail)


def _queue_digest(tournament, now) -> None:
    """The digest day is stamped only when a digest was queued, so the activity log records only
    days one went out, and an application that arrives later on a quiet day still gets one."""
    today = timezone.localdate(now, timezone=tournament_tz(tournament))
    if tournament.pending_digest_sent_on != today and queue_pending_digest(tournament, now):
        tournament.pending_digest_sent_on = today
        tournament.save(update_fields=["pending_digest_sent_on"])


#: In this order: holds expire first, so the digest no longer counts them.
STEPS = (
    ("hold expiries", _expire_holds),
    ("bed changes", settle_changes),
    ("approval digest", _queue_digest),
    ("draft reminders", remind_due_drafts),
    ("overdue enquiries", release_overdue_assignments),
)


def run_timed_work(tournament_id, now) -> bool:
    """One pass over the tournament as of ``now``. Each step has its own transaction and
    tournament lock, so a step that fails is rolled back alone and logged, and the others still
    run. Returns whether every step worked; an archived tournament raises
    ``TournamentArchived``."""
    failed = ""
    for name, step in STEPS:
        try:
            with transaction.atomic():
                step(lock_tournament(tournament_id), now)
        except TournamentArchived:
            raise
        except Exception:
            logger.exception("Timed work failed for tournament %s: %s", tournament_id, name)
            failed = name
    _count_failure(tournament_id, now, failed)
    return not failed


def _count_failure(tournament_id, now, failed_step: str) -> None:
    """Count a run with a failed step into the tournament's streak, or end the streak after a run
    where every step worked. Outside the steps' transactions, so a step's rollback keeps it, and
    under the tournament's lock, so a "Run now" and the scheduler's run take turns. A failure
    to count is logged and stops nothing."""
    try:
        with transaction.atomic():
            lock_tournament(tournament_id)
            if not failed_step:
                for streak in TimedWorkStreak.objects.filter(tournament_id=tournament_id):
                    streak.delete()  # its end reaches the tournament's Activity
                return
            _, created = TimedWorkStreak.objects.get_or_create(
                tournament_id=tournament_id,
                defaults={"started_at": now, "last_failed_at": now, "last_step": failed_step},
            )
            if not created:
                TimedWorkStreak.objects.filter(tournament_id=tournament_id).update(
                    failed_runs=F("failed_runs") + 1, last_failed_at=now, last_step=failed_step
                )
    except TournamentArchived:
        return  # archived meanwhile: read-only, and its streak no longer counts
    except Exception:
        logger.exception("Counting the timed work of tournament %s failed", tournament_id)


class Command(BaseCommand):
    help = (
        "Expire application holds and waiting bed changes, queue the timed volunteer mail and "
        "unassign overdue enquiries; delete the applications nobody confirmed (idempotent)."
    )

    def add_arguments(self, parser):
        # "Run now" on the Sending messages page: not the scheduler's own run.
        parser.add_argument("--manual", action="store_true", help=argparse.SUPPRESS)

    def handle(self, *args, **options):
        now = timezone.now()
        try:
            delete_expired(now)
        except Exception:
            logger.exception("Deleting the unconfirmed applications failed")
            self.stderr.write("Failed for the unconfirmed applications; see the server log.")
        live = Tournament.objects.filter(is_archived=False).order_by("pk")
        failed = []
        for tournament_id in live.values_list("pk", flat=True):
            try:
                worked = run_timed_work(tournament_id, now)
            except TournamentArchived:
                continue  # archived since the list was read: read-only
            if not worked:
                failed.append(str(tournament_id))
        if not options["manual"]:  # the scheduler's healthcheck reads this
            NotifierStatus.objects.update_or_create(
                pk=1, defaults={"timed_work_at": timezone.now()}
            )
        if failed:  # Run now on the Sending messages page shows this as a problem
            self.stderr.write(f"Failed for tournament(s) {', '.join(failed)}; see the server log.")
