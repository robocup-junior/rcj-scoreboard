"""Reading a mailbox over IMAP (stdlib ``imaplib``), as little of it as the fetch command needs.

``open_mailbox`` is the one place that talks to a mail server; tests replace it. A failure is
reported as :class:`MailboxError` with a fixed sentence: what the server or the library said is
never passed on, because it may quote the sign-in.
"""

import imaplib
from contextlib import contextmanager, suppress

from core.enquiries.inbound import MAX_BYTES
from core.enquiries.mailboxes import Account

#: Seconds before a mail server that does not answer is given up on.
TIMEOUT = 20
#: The most e-mails one run takes from one mailbox; the next run takes the rest.
BATCH = 50


class MailboxError(Exception):
    """The mailbox could not be read. Its text is safe to store and to show."""


class Mailbox:
    """An open, signed-in mailbox."""

    def __init__(self, connection):
        self._connection = connection

    def unread_uids(self) -> list[bytes]:
        """The ids of the unread e-mails, oldest first."""
        status, data = self._connection.uid("SEARCH", None, "UNSEEN")
        if status != "OK":
            raise MailboxError("The mailbox did not list its unread e-mails.")
        return (data[0] or b"").split()

    def unread(self) -> list[tuple[str, bytes]]:
        """``(uid, raw e-mail)`` of the unread e-mails, oldest first, at most ``BATCH``. Reading
        does not mark them read. Each is cut at ``MAX_BYTES``."""
        found = []
        for uid in self.unread_uids()[:BATCH]:
            status, parts = self._connection.uid("FETCH", uid, f"(BODY.PEEK[]<0.{MAX_BYTES}>)")
            raw = next(
                (part[1] for part in parts or [] if isinstance(part, tuple) and len(part) > 1),
                None,
            )
            if status == "OK" and raw:
                found.append((uid.decode("ascii", errors="replace"), bytes(raw)))
        return found

    def mark_read(self, uid: str) -> None:
        self._connection.uid("STORE", uid, "+FLAGS", "(\\Seen)")


@contextmanager
def open_mailbox(account: Account):
    """Sign in to ``account``'s mailbox and yield it as a :class:`Mailbox`."""
    try:
        connection = imaplib.IMAP4_SSL(account.host, account.port, timeout=TIMEOUT)
    except OSError, imaplib.IMAP4.error:
        raise MailboxError(f"Could not reach the mail server {account.host}.") from None
    try:
        try:
            connection.login(account.user, account.password)
        except OSError, imaplib.IMAP4.error:
            raise MailboxError("The mail server refused the sign-in.") from None
        try:
            status, _ = connection.select(account.folder)
        except OSError, imaplib.IMAP4.error:
            status = "NO"
        if status != "OK":
            raise MailboxError(f"The mailbox has no folder {account.folder}.")
        try:
            yield Mailbox(connection)
        except OSError, imaplib.IMAP4.error:
            raise MailboxError("The mail server stopped answering.") from None
    finally:
        with suppress(OSError, imaplib.IMAP4.error):
            connection.logout()
