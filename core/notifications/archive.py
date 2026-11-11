"""What archiving a tournament does to notifications (called inside the archive transaction).

Queued mail (notifications and composed mail) is dropped. Opt-ins and the mail log stay.
Visitors' follows and the planner's bookkeeping (item and recipient state) are deleted, and
a follower's address is blanked in the mail rows that were sent to it (a stranger's address
must not outlive the follow; an address that also has an opt-in stays, as the opt-in does).
"""

from django.db.models import Q

from core.models import (
    NotificationOptIn,
    NotificationRecipientState,
    NotifiedItemState,
    OutboundEmail,
    TeamFollow,
)


def purge_for_archive(tournament) -> dict:
    dropped = OutboundEmail.objects.filter(
        tournament=tournament,
        status__in=["queued", "sending"],
    ).update(status="dropped", reason="Tournament archived.")
    opted = {
        e.lower()
        for e in NotificationOptIn.objects.filter(tournament=tournament).values_list(
            "email", flat=True
        )
    }
    followers = {
        e.lower()
        for e in TeamFollow.objects.filter(tournament=tournament).values_list("email", flat=True)
    }
    # Follow rows may already have cascaded away with a deleted team. Mail keeps its origin.
    followers.update(
        e.lower()
        for e in OutboundEmail.objects.filter(
            tournament=tournament, kind__in=OutboundEmail.NOTIFICATION_KINDS
        )
        .filter(Q(kind=OutboundEmail.Kind.FOLLOW_CONFIRM) | Q(payload__follow_stops__isnull=False))
        .values_list("to_email", flat=True)
        if e
    )
    strangers = followers - opted
    for email in strangers:
        OutboundEmail.objects.filter(
            tournament=tournament,
            kind__in=OutboundEmail.NOTIFICATION_KINDS,
            to_email__iexact=email,
        ).update(to_email="", dedupe_key=None)
    follows = TeamFollow.objects.filter(tournament=tournament).delete()[0]
    NotifiedItemState.objects.filter(tournament=tournament).delete()
    NotificationRecipientState.objects.filter(tournament=tournament).delete()
    return {"dropped": dropped, "follows": follows}
