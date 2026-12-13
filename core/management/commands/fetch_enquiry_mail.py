"""Read the enquiry mailboxes of every live tournament and store their new e-mails as enquiries.

Each mailbox is read once, also when several tournaments share it. An e-mail is marked read only
after it is stored, so a run that stops half-way loses nothing. A mailbox that cannot be read is
noted on its settings page and the next one is read: one failing mailbox never stops the others.
The command sends nothing and answers nobody.

It is its own command so that a mail server that hangs or refuses never delays the notifications
(``generate_regular_notifications``, ``send_due_notifications``). Run it on a schedule
(docs/deploy.md). Safe to run again: an e-mail is stored once.

    python manage.py fetch_enquiry_mail
"""

import logging

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.archive import TournamentArchived
from core.enquiries import imap
from core.enquiries.inbound import receive
from core.enquiries.mailboxes import accounts, live_readers, read_addresses

logger = logging.getLogger(__name__)

NOT_CONFIGURED = "The deployment has no sign-in for this mailbox (ENQUIRY_MAILBOXES)."
STORE_FAILED = "An e-mail could not be stored. It stays unread and is tried again."
READ_FAILED = "The mailbox could not be read. It is tried again on the next run."


def fetch(address: str, account) -> tuple[int, str]:
    """Store the unread e-mails of the mailbox ``address``. Returns how many were stored and what
    failed, in words ("" for nothing)."""
    if account is None:
        return 0, NOT_CONFIGURED
    stored, error = 0, ""
    try:
        with imap.open_mailbox(account) as mailbox:
            for uid, raw in mailbox.unread():
                try:
                    message = receive(address, raw)
                except TournamentArchived:
                    continue  # archived since the run began: the e-mail stays for the next run
                except Exception as exc:
                    # One e-mail we cannot store must not block the ones behind it. The log
                    # names the mailbox and the error's type: never the e-mail or the sign-in.
                    logger.error(
                        "fetch_enquiry_mail: could not store an e-mail of %s (%s)",
                        address,
                        type(exc).__name__,
                    )
                    error = STORE_FAILED
                    continue
                mailbox.mark_read(uid)
                if message is not None:
                    stored += 1
    except imap.MailboxError as exc:
        error = str(exc)
    return stored, error


def note_run(address: str, now, stored: int, error: str) -> None:
    """Keep the outcome of this run on the mailbox of every tournament that reads ``address``."""
    for row in live_readers(address):
        row.last_checked_at = now
        row.last_fetched = stored
        row.last_error = error[:300]
        row.save(update_fields=["last_checked_at", "last_fetched", "last_error"])


class Command(BaseCommand):
    help = "Read the tournaments' enquiry mailboxes and store new e-mails as enquiries."

    def handle(self, *args, **options):
        configured = accounts()
        for address in read_addresses():
            try:
                stored, error = fetch(address, configured.get(address))
            except Exception as exc:
                # Whatever goes wrong with one mailbox, the next one is still read. The log
                # names the error's type only: its text may quote the sign-in.
                logger.error(
                    "fetch_enquiry_mail: %s could not be read (%s)", address, type(exc).__name__
                )
                stored, error = 0, READ_FAILED
            note_run(address, timezone.now(), stored, error)
            if error:
                logger.warning("fetch_enquiry_mail: %s: %s", address, error)
            self.stdout.write(f"{address}: {stored} stored" + (f"; {error}" if error else ""))
