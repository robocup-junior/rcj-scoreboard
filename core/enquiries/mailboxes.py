"""Which mailbox a tournament reads, and how the deployment signs in to it.

The sign-in (server, user name, password) of every mailbox is in the deployment's settings
(``ENQUIRY_MAILBOXES``, docs/deploy.md), keyed by the mailbox's address. Only the operator can
authorize a tournament ID. A saved selection is not a grant: always check the current settings.
"""

from dataclasses import dataclass, field

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import QuerySet

from core.enquiries.models import EnquiryMailbox


@dataclass(frozen=True)
class Account:
    """How to sign in to one mailbox. The password stays out of ``repr``."""

    address: str
    tournament_ids: frozenset[int]
    host: str = field(repr=False)
    user: str = field(repr=False)
    password: str = field(repr=False)
    port: int = 993
    folder: str = field(default="INBOX", repr=False)


def accounts() -> dict[str, Account]:
    """Mailboxes with an explicit, nonempty list of tournament IDs. Slugs can change hands."""
    found = {}
    configured = settings.ENQUIRY_MAILBOXES
    if not isinstance(configured, dict):
        return found
    for address, values in configured.items():
        if not isinstance(values, dict) or not values.get("host"):
            continue
        ids = values.get("tournament_ids")
        if not isinstance(ids, list) or not ids or any(type(i) is not int or i <= 0 for i in ids):
            continue
        address = address.strip().lower()
        try:
            validate_email(address)
            port = int(values.get("port") or 993)
        except ValidationError, TypeError, ValueError:
            continue
        found[address] = Account(
            address=address,
            tournament_ids=frozenset(ids),
            host=str(values["host"]),
            user=str(values.get("user") or address),
            password=str(values.get("password") or ""),
            port=port,
            folder=str(values.get("folder") or "INBOX"),
        )
    return found


def accounts_for(tournament_id: int) -> dict[str, Account]:
    """The mailboxes this tournament may choose, test and use for replies."""
    return {
        a: account for a, account in accounts().items() if tournament_id in account.tournament_ids
    }


def mailbox_of(tournament) -> EnquiryMailbox | None:
    """The current selection, only while the deployment still permits it."""
    return EnquiryMailbox.objects.filter(
        tournament=tournament, address__in=accounts_for(tournament.pk)
    ).first()


def live_readers(address: str) -> QuerySet[EnquiryMailbox]:
    """Only live tournaments that both selected and may still read this address."""
    account = accounts().get(address)
    if account is None:
        return EnquiryMailbox.objects.none()
    return (
        EnquiryMailbox.objects.filter(
            address=address, tournament_id__in=account.tournament_ids, tournament__is_archived=False
        )
        .select_related("tournament")
        .order_by("-tournament__start_date", "tournament_id")
    )


def read_addresses() -> list[str]:
    """Addresses with at least one authorized live reader."""
    configured = accounts()
    rows = EnquiryMailbox.objects.filter(tournament__is_archived=False, address__in=configured)
    return sorted(
        {
            address
            for address, pk in rows.values_list("address", "tournament_id")
            if pk in configured[address].tournament_ids
        }
    )


def default_reader(readers: list[EnquiryMailbox]) -> EnquiryMailbox | None:
    """Of the tournaments that share a mailbox, the one an e-mail from an unknown sender goes to:
    the one that takes unknown senders, the latest by start date when several (or none) do."""
    takers = [row for row in readers if row.takes_unknown_senders]
    return next(iter(takers or readers), None)
