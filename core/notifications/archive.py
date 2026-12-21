"""What archiving a tournament does to notifications (called inside the archive transaction).

Queued mail (notifications and composed mail) is dropped (``drop_queued_mail``), always.
Opt-ins and the mail log stay. ``forget_followers`` deletes visitors' follows and blanks a
follower's address in the mail rows that were sent to it (a stranger's address must not outlive
the follow; an address that also has an opt-in stays, as the opt-in does).
``forget_planner_state`` deletes the planner's bookkeeping (item and recipient state). Both run
only while deleting personal data is switched on (``core.retention_switch``), through
``core.teams.contact_retention``.
"""

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from core.activity.audit import REDACTED, redact_for_audit
from core.enquiries.models import Enquiry, EnquiryMessage
from core.models import (
    NotificationOptIn,
    NotificationRecipientState,
    NotifiedItemState,
    OutboundEmail,
    TeamFollow,
)


def redact_action_addresses(mails, email: str) -> None:
    """Remove a visitor address from these mail actions while retaining the action trail.

    Runs whatever the site switch ``archive_deletes_data`` says: archiving reaches it only with
    the switch on (``forget_followers``), and a rejoining visitor's queued mail is deleted either
    way, so its entries would keep the address with no row left to find them by (#692)."""
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(OutboundEmail),
        object_id__in=mails.values("pk"),
    )
    for entry in entries:
        changes = dict(entry.changes or {})
        if "to_email" in changes:
            changes["to_email"] = [redact_for_audit(value) for value in changes["to_email"]]
        LogEntry.objects.filter(pk=entry.pk).update(
            changes=changes, object_repr=entry.object_repr.replace(email, REDACTED)
        )


def drop_queued_mail(tournament) -> int:
    """Drop the tournament's unsent mail; returns how many were dropped."""
    # A sent enquiry reply locks its enquiry, then its mail (``record_sent_reply``), and the
    # archive deletes enquiries after this: lock those enquiries first, or the two deadlock.
    list(
        Enquiry.objects.select_for_update()
        .filter(
            pk__in=EnquiryMessage.objects.filter(
                outbound__tournament=tournament, outbound__status__in=["queued", "sending"]
            ).values("enquiry_id")
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    return OutboundEmail.objects.filter(
        tournament=tournament,
        status__in=["queued", "sending"],
    ).update(status="dropped", reason="Tournament archived.")


def _followers(tournament) -> tuple[set[str], set[str]]:
    """``(follows, strangers)``: the addresses following a team, and the followers' addresses
    without an opt-in, which the mail rows must not keep. Lowercased."""
    opted = {
        e.lower()
        for e in NotificationOptIn.objects.filter(tournament=tournament).values_list(
            "email", flat=True
        )
    }
    follows = {
        e.lower()
        for e in TeamFollow.objects.filter(tournament=tournament).values_list("email", flat=True)
    }
    followers = set(follows)
    # Follow rows may already have cascaded away with a deleted team. Mail keeps its origin.
    followers.update(
        e.lower()
        for e in OutboundEmail.objects.filter(
            tournament=tournament, kind__in=OutboundEmail.NOTIFICATION_KINDS
        )
        .filter(
            Q(kind=OutboundEmail.Kind.FOLLOW_CONFIRM)
            | Q(payload__follow_stops__isnull=False)
            | Q(payload__follow_origin=True)
        )
        .values_list("to_email", flat=True)
        if e
    )
    return follows, followers - opted


def followers_to_forget(tournament) -> set[str]:
    """The addresses ``forget_followers`` would remove from ``tournament``."""
    follows, strangers = _followers(tournament)
    return follows | strangers


def forget_followers(tournament) -> int:
    """Delete the follows and blank the strangers' addresses in the mail rows. Returns how many
    addresses were forgotten."""
    follows, strangers = _followers(tournament)
    for email in strangers:
        mails = OutboundEmail.objects.filter(
            tournament=tournament,
            kind__in=OutboundEmail.NOTIFICATION_KINDS,
            to_email__iexact=email,
        )
        redact_action_addresses(mails, email)
        mails.update(to_email="", dedupe_key=None)
    TeamFollow.objects.filter(tournament=tournament).delete()
    return len(follows | strangers)


def planner_addresses(tournament) -> int:
    """How many addresses the planner's bookkeeping (item and recipient state) holds."""
    items = NotifiedItemState.objects.filter(tournament=tournament).values_list("email")
    seen = NotificationRecipientState.objects.filter(tournament=tournament).values_list("email")
    return items.union(seen).count()


def forget_planner_state(tournament) -> int:
    """Delete the planner's bookkeeping; returns how many addresses it held."""
    count = planner_addresses(tournament)
    NotifiedItemState.objects.filter(tournament=tournament).delete()
    NotificationRecipientState.objects.filter(tournament=tournament).delete()
    return count
