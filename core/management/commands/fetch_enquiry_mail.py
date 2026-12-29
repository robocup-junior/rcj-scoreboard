"""Read the enquiry mailboxes of every live tournament and store their new e-mails as enquiries.

Each mailbox is read once, also when several tournaments share it. An e-mail is marked read only
after it is stored, so a run that stops half-way loses nothing. An e-mail that cannot be processed
is set aside: it stays in the mailbox, unread and flagged, later runs skip it, and the mailbox's
settings page shows how many there are and why. A mailbox that cannot be read is noted on that
page too and tried again on the next run; the next mailbox is still read. The command sends
nothing and answers nobody.

It is its own command so that a mail server that hangs or refuses never delays the notifications
(``generate_regular_notifications``, ``send_due_notifications``). Run it on a schedule
(docs/deploy.md). Safe to run again: an e-mail is stored once.

    python manage.py fetch_enquiry_mail
"""

import logging
from dataclasses import dataclass

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_noop

from core.archive import TournamentArchived
from core.enquiries import imap
from core.enquiries.inbound import NoReader, Unprocessable, receive
from core.enquiries.mailboxes import accounts, live_readers, read_addresses

logger = logging.getLogger(__name__)

# Kept with the mailbox in English; its page translates them.
NOT_MARKED_READ = gettext_noop(
    "The mailbox did not mark an e-mail read. The next run will try again."
)
READ_FAILED = gettext_noop("The mailbox could not be read.")
NOT_HANDED_OVER = gettext_noop("The e-mail server did not hand the e-mail over.")
NOT_STORED = "The e-mail could not be stored ({error})."  # not translated: core.mail.reasons
NOT_SET_ASIDE = gettext_noop(
    "An e-mail could not be processed, and the mailbox did not take the flag that sets it aside."
)


@dataclass
class Run:
    """What one run did with one mailbox. The sentences are fixed: they never quote an e-mail,
    the mail server or the sign-in."""

    stored: int = 0
    #: What stopped the run or part of it; the next run tries again.
    error: str = ""
    #: How many e-mails are set aside in the mailbox. None when the run could not count them.
    set_aside: int | None = None
    #: Why this run set its last e-mail aside; empty when it set none aside.
    reason: str = ""


def fetch(address: str) -> Run:
    """Store the unread e-mails of the mailbox ``address`` and set aside the ones that cannot be
    processed."""
    run = Run()
    if not live_readers(address).exists():
        return run
    account = accounts()[address]
    try:
        with imap.open_mailbox(account) as mailbox:
            for uid, raw in mailbox.unread():
                try:
                    if raw is None:
                        raise Unprocessable(NOT_HANDED_OVER)
                    message = receive(address, raw, uid_key=mailbox.uid_key(uid))
                except NoReader, TournamentArchived:
                    continue  # archived since the run began: the e-mail stays where it is
                except Unprocessable as exc:
                    reason = str(exc)
                except Exception as exc:
                    # The reason names the error's type: never its text, which may quote the
                    # e-mail.
                    reason = NOT_STORED.format(error=type(exc).__name__)
                else:
                    run.stored += message is not None
                    if not mailbox.mark_read(uid):
                        run.error = NOT_MARKED_READ
                    continue
                # One e-mail we cannot process must not block the ones behind it, and must not
                # be tried on every run. It stays in the mailbox for a person to read.
                logger.warning("fetch_enquiry_mail: set an e-mail of %s aside: %s", address, reason)
                run.reason = reason
                if not mailbox.set_aside(uid):
                    run.error = NOT_SET_ASIDE
            run.set_aside = mailbox.set_aside_count()
    except imap.MailboxError as exc:
        run.error = str(exc)
    return run


@transaction.atomic
def note_run(address: str, now, run: Run) -> None:
    """Don't write a run's results over those of a newly selected mailbox."""
    for row in live_readers(address).select_for_update(of=("self",)):
        row.last_checked_at = now
        row.last_fetched = run.stored
        row.last_error = run.error[:300]
        if run.set_aside is not None:
            row.set_aside = run.set_aside
        if run.reason:
            row.set_aside_reason = run.reason[:300]
        elif run.set_aside == 0:
            row.set_aside_reason = ""
        row.save(
            update_fields=[
                "last_checked_at",
                "last_fetched",
                "last_error",
                "set_aside",
                "set_aside_reason",
            ]
        )


class Command(BaseCommand):
    help = "Read the tournaments' enquiry mailboxes and store new e-mails as enquiries."

    def handle(self, *args, **options):
        for address in read_addresses():
            try:
                run = fetch(address)
            except Exception as exc:
                # Whatever goes wrong with one mailbox, the next one is still read. The log
                # names the error's type only: its text may quote the sign-in.
                logger.error(
                    "fetch_enquiry_mail: %s could not be read (%s)", address, type(exc).__name__
                )
                run = Run(error=READ_FAILED)
            note_run(address, timezone.now(), run)
            if run.error:
                logger.warning("fetch_enquiry_mail: %s: %s", address, run.error)
            line = f"{address}: {run.stored} stored"
            if run.set_aside:
                line += f"; {run.set_aside} set aside"
            if run.error:
                line += f"; {run.error}"
            self.stdout.write(line)
