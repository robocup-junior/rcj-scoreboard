"""What archiving a tournament does to notifications (called inside the archive transaction).

Queued notification mail is dropped. Opt-ins and the mail log stay.
Visitors' follows and the planner's bookkeeping (item and recipient state) are deleted, and
a follower's address is blanked in the mail rows that were sent to it (a stranger's address
must not outlive the follow; an address that also has an opt-in stays, as the opt-in does).
"""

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
        kind__in=OutboundEmail.NOTIFICATION_KINDS,
        status__in=["queued", "sending"],
    ).update(status="dropped", reason="Tournament archived.")
    opted = {
        e.lower()
        for e in NotificationOptIn.objects.filter(tournament=tournament).values_list(
            "email", flat=True
        )
    }
    strangers = {
        e.lower()
        for e in TeamFollow.objects.filter(tournament=tournament).values_list("email", flat=True)
    } - opted
    for email in strangers:
        OutboundEmail.objects.filter(
            tournament=tournament,
            kind__in=OutboundEmail.NOTIFICATION_KINDS,
            to_email__iexact=email,
        ).update(to_email="")
    follows = TeamFollow.objects.filter(tournament=tournament).delete()[0]
    NotifiedItemState.objects.filter(tournament=tournament).delete()
    NotificationRecipientState.objects.filter(tournament=tournament).delete()
    return {"dropped": dropped, "follows": follows}
