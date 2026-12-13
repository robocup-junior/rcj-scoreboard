"""Which mailbox a tournament reads, and how the deployment signs in to it.

The sign-in (server, user name, password) of every mailbox is in the deployment's settings
(``ENQUIRY_MAILBOXES``, docs/deploy.md), keyed by the mailbox's address. A tournament only names
an address (``EnquiryMailbox``), so no password is ever in the database, the activity log or a
form.
"""

from dataclasses import dataclass, field

from django.conf import settings

from core.enquiries.models import EnquiryMailbox


@dataclass(frozen=True)
class Account:
    """How to sign in to one mailbox. The password stays out of ``repr``."""

    address: str
    host: str
    user: str
    password: str = field(repr=False)
    port: int = 993
    folder: str = "INBOX"


def accounts() -> dict[str, Account]:
    """The deployment's mailboxes by address (lower case). An entry without a server is left
    out: the settings page then does not offer it."""
    found = {}
    for address, values in settings.ENQUIRY_MAILBOXES.items():
        if not isinstance(values, dict) or not values.get("host"):
            continue
        address = address.strip().lower()
        found[address] = Account(
            address=address,
            host=str(values["host"]),
            user=str(values.get("user") or address),
            password=str(values.get("password") or ""),
            port=int(values.get("port") or 993),
            folder=str(values.get("folder") or "INBOX"),
        )
    return found


def mailbox_of(tournament) -> EnquiryMailbox | None:
    """``tournament``'s mailbox, None when it reads none."""
    return EnquiryMailbox.objects.filter(tournament=tournament).exclude(address="").first()


def live_readers(address: str) -> list[EnquiryMailbox]:
    """The mailbox rows of the tournaments that read ``address`` and are not archived."""
    return list(
        EnquiryMailbox.objects.filter(address=address, tournament__is_archived=False)
        .select_related("tournament")
        .order_by("-tournament__start_date", "tournament_id")
    )


def read_addresses() -> list[str]:
    """Every address a live tournament reads."""
    rows = EnquiryMailbox.objects.filter(tournament__is_archived=False).exclude(address="")
    return sorted(set(rows.values_list("address", flat=True)))


def default_reader(readers: list[EnquiryMailbox]) -> EnquiryMailbox | None:
    """Of the tournaments that share a mailbox, the one an e-mail from an unknown sender goes to:
    the one that takes unknown senders, the latest by start date when several (or none) do."""
    takers = [row for row in readers if row.takes_unknown_senders]
    return next(iter(takers or readers), None)
