"""What archiving a tournament does to notifications (called inside the archive transaction).

Queued deliveries are dropped. Opt-ins and the delivery log stay (like the mail log); later
data that belongs to strangers or only drives planning (follows, item state) is deleted by
``purge_for_archive``'s additions in the PRs that introduce it.
"""

from core.models import NotificationDelivery


def purge_for_archive(tournament) -> dict:
    dropped = NotificationDelivery.objects.filter(
        tournament=tournament, status__in=["queued", "sending"]
    ).update(status="dropped", reason="Tournament archived.")
    return {"dropped": dropped}
