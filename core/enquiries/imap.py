"""Reading a mailbox over IMAP (stdlib ``imaplib``), as little of it as the fetch command needs.

``open_mailbox`` is the one place that talks to a mail server; tests replace it. A failure is
reported as :class:`MailboxError` with a fixed sentence: what the server or the library said is
never passed on, because it may quote the sign-in.

An e-mail that cannot be processed is set aside: it stays in the mailbox, unread, and gets the
flag ``\\Flagged`` (a star or a flag in a mail program). Every IMAP server keeps that flag; a
keyword of our own or a folder is not there on each of them. The command reads the unread
e-mails without the flag, so it skips an unread e-mail a person flagged by hand as well.
"""

import imaplib
import ssl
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

    def _search(self, *criteria: str) -> list[bytes]:
        status, data = self._connection.uid("SEARCH", None, *criteria)
        if status != "OK":
            raise MailboxError("The mailbox did not list its unread e-mails.")
        return (data[0] or b"").split()

    def unread_uids(self) -> list[bytes]:
        """The ids of the unread e-mails that are not set aside, oldest first."""
        return self._search("UNSEEN", "UNFLAGGED")

    def set_aside_count(self) -> int:
        """How many e-mails are set aside: unread and flagged."""
        return len(self._search("UNSEEN", "FLAGGED"))

    def unread(self) -> list[tuple[str, bytes | None]]:
        """``(uid, raw e-mail)`` of the unread e-mails that are not set aside, oldest first, at
        most ``BATCH``. Reading does not mark them read. Each is cut at ``MAX_BYTES``. The raw
        e-mail is None when the server did not hand it over."""
        found = []
        for uid in self.unread_uids()[:BATCH]:
            status, parts = self._connection.uid("FETCH", uid, f"(BODY.PEEK[]<0.{MAX_BYTES}>)")
            raw = next(
                (part[1] for part in parts or [] if isinstance(part, tuple) and len(part) > 1),
                None,
            )
            found.append(
                (
                    uid.decode("ascii", errors="replace"),
                    bytes(raw) if status == "OK" and raw else None,
                )
            )
        return found

    def mark_read(self, uid: str) -> None:
        self._connection.uid("STORE", uid, "+FLAGS", "(\\Seen)")

    def set_aside(self, uid: str) -> bool:
        """Flag the e-mail so that later runs skip it. It stays unread. False when the mailbox
        did not take the flag."""
        status, _ = self._connection.uid("STORE", uid, "+FLAGS", "(\\Flagged)")
        return status == "OK"


@contextmanager
def open_mailbox(account: Account):
    """Sign in to ``account``'s mailbox and yield it as a :class:`Mailbox`."""
    try:
        # imaplib's own default context checks no certificate: a server in the middle would
        # get the password.
        connection = imaplib.IMAP4_SSL(
            account.host, account.port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT
        )
    except OSError, imaplib.IMAP4.error:
        raise MailboxError(f"Could not reach the e-mail server {account.host}.") from None
    try:
        try:
            connection.login(account.user, account.password)
        except OSError, imaplib.IMAP4.error:
            raise MailboxError("The e-mail server refused the sign-in.") from None
        try:
            status, _ = connection.select(account.folder)
        except OSError, imaplib.IMAP4.error:
            status = "NO"
        if status != "OK":
            raise MailboxError(f"The mailbox has no folder {account.folder}.")
        try:
            yield Mailbox(connection)
        except OSError, imaplib.IMAP4.error:
            raise MailboxError("The e-mail server stopped answering.") from None
    finally:
        with suppress(OSError, imaplib.IMAP4.error):
            connection.logout()
