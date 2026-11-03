"""What archiving a tournament does to notifications (called inside the archive transaction).

Queued deliveries are dropped. Opt-ins and the delivery log stay (like the mail log).
Visitors' follows and the planner's bookkeeping (item and recipient state) are deleted.
"""

from core.models import (
    NotificationDelivery,
    NotificationRecipientState,
    NotifiedItemState,
    TeamFollow,
)


def purge_for_archive(tournament) -> dict:
    dropped = NotificationDelivery.objects.filter(
        tournament=tournament, status__in=["queued", "sending"]
    ).update(status="dropped", reason="Tournament archived.")
    follows = TeamFollow.objects.filter(tournament=tournament).delete()[0]
    NotifiedItemState.objects.filter(tournament=tournament).delete()
    NotificationRecipientState.objects.filter(tournament=tournament).delete()
    return {"dropped": dropped, "follows": follows}
