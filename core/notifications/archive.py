"""What archiving a tournament does to notifications (called inside the archive transaction).

Queued notification mail is dropped. Opt-ins and the mail log stay.
Visitors' follows and the planner's bookkeeping (item and recipient state) are deleted.
"""

from core.models import (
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
    follows = TeamFollow.objects.filter(tournament=tournament).delete()[0]
    NotifiedItemState.objects.filter(tournament=tournament).delete()
    NotificationRecipientState.objects.filter(tournament=tournament).delete()
    return {"dropped": dropped, "follows": follows}
