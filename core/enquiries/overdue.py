"""Freeing an assigned enquiry whose reply is overdue (Shape 9): the timed job
(``generate_regular_notifications``) sets it back to Nobody, so everyone who sees it knows they
may answer. The enquiry's thread gets a staff note and the change log records the change, both
with the reason. The reply's due time is the tournament's response time for enquiries
(``core.people.response_times``); an enquiry assigned after it went overdue keeps its assignee,
who took it on knowing. Migration 0012 dates the assignments made before it to the migration, so
the release spares those already overdue then and frees them at a later due time."""

from django.db import transaction

from core.activity.audit import audit_context
from core.enquiries import access, service
from core.enquiries.models import Enquiry
from core.models.hours import tournament_tz
from core.people import response_times

REASON = "The reply was overdue."  # not translated: kept in the change log


def release_overdue_assignments(tournament, now) -> int:
    """Unassign the enquiries of ``tournament`` whose reply was due before ``now``. Returns how
    many were freed."""
    tz = tournament_tz(tournament)
    assigned = access.with_waiting_since(
        access.awaiting_reply(Enquiry.objects.filter(tournament=tournament, assignee__isnull=False))
    ).select_related("assignee")
    released = 0
    for enquiry in assigned:
        due = response_times.due(tournament, "enquiries", enquiry.waiting_since, tz)
        if due is None or due > now:
            continue
        if due <= enquiry.waiting_since:
            # Due the moment the asker wrote (a tournament day, or a date already past): Overdue
            # shows it, but freeing it would take every enquiry from its assignee at each follow-up.
            continue
        if enquiry.assigned_at is None or enquiry.assigned_at >= due:
            continue
        with transaction.atomic():
            # A reply sent since the list was read no longer waits: ``deliver_reply`` takes only
            # the enquiry's row lock, not the tournament's.
            locked = Enquiry.objects.select_for_update().filter(pk=enquiry.pk)
            if not access.awaiting_reply(locked).values_list("pk", flat=True):
                continue
            holder = enquiry.assignee
            enquiry.unassigned_from, enquiry.assignee = holder, None
            with audit_context(additional_data={"reason": REASON}):
                enquiry.save(update_fields=["assignee", "unassigned_from"])
            local = due.astimezone(tz)
            service.add_note(
                enquiry,
                None,
                f"No longer assigned to {holder.get_full_name() or holder.email}: the reply was "
                f"due {local:%a} {local.day} {local:%b}, {local:%H:%M %Z}. Anyone who sees this "
                "enquiry may answer it.",  # not translated: kept in the thread
            )
        released += 1
    return released
