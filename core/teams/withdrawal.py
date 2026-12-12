"""Withdrawing a team from the whole tournament (TM-030): every stage at once.

It does what the per-stage Withdraw does, in each of the team's stages: the active entries
become withdrawn and nothing else changes. No match or run is forfeited, moved or cancelled
and no calendar item is touched; the confirm page lists them for the organizer to decide
(``consequences``), and each stage keeps its open-match to-do until none is left.
"""

from dataclasses import dataclass

from django.db import connection
from django.db.models import Q
from django.utils import timezone

from core.models import Stage, StageEntry
from rescue.models import RescueRun
from soccer.models import Match


@dataclass
class Consequences:
    """What withdrawing ``team`` changes (``entries``) and what it leaves to the organizer."""

    #: Active entries: each becomes withdrawn.
    entries: list
    #: Advanced, eliminated or already withdrawn entries: they stay as they are.
    kept_entries: list
    #: Scheduled soccer matches (not byes) the team plays in: they stay scheduled.
    matches: list
    #: Rescue runs not yet played: they stay scheduled.
    runs: list
    #: Published calendar items the team is invited to that have not ended or been cancelled.
    events: list
    #: The team's contacts: the people the reminders go to.
    contact_count: int
    #: Upcoming items the contacts still get reminders for. Reminders read the published
    #: schedule, so an unpublished cancel or team change still counts until it is published.
    reminder_count: int


def _entries(team):
    return StageEntry.objects.filter(team=team).select_related("stage").order_by("stage__order")


def _reminder_count(team, now) -> int:
    """The team's items in the notification providers (what the reminder planner reads) that
    start after ``now`` and are neither finished nor cancelled."""
    from core.notifications.items import all_items

    return len(
        {
            item.key
            for item in all_items(team.league.tournament)
            if item.scope[0].startswith("team")
            and item.scope[1] == team.pk
            and not item.finished
            and not item.cancelled
            and item.start
            and item.start > now
        }
    )


def consequences(team) -> Consequences:
    from core.team_events.display import events_for_team

    entries = list(_entries(team))
    now = timezone.now()
    return Consequences(
        entries=[e for e in entries if e.status == StageEntry.Status.ACTIVE],
        kept_entries=[e for e in entries if e.status != StageEntry.Status.ACTIVE],
        matches=list(
            Match.objects.filter(
                stage__league=team.league, status=Match.Status.SCHEDULED, is_bye=False
            )
            .filter(Q(home_team=team) | Q(away_team=team))
            .select_related("stage", "home_team", "away_team")
            .order_by("scheduled_start", "number", "pk")
        ),
        runs=list(
            RescueRun.objects.filter(team=team, status__in=RescueRun.OPEN_STATUSES)
            .select_related("stage", "field", "round")
            .order_by("start_time", "pk")
        ),
        events=[
            event
            for event in events_for_team(team, public=False)
            if not event.is_cancelled and event.ends_at >= now
        ],
        contact_count=team.contacts.count(),
        reminder_count=_reminder_count(team, now),
    )


def withdraw_from_tournament(team) -> list:
    """Withdraw ``team``'s active entries in every stage; returns them.

    Call inside ``transaction.atomic()`` with the tournament row already locked
    (``core.archive.lock_tournament``): the stages are locked next, then the entries, the same
    order as every other StageEntry writer. Each entry is saved on its own, so the audit log
    records every change.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("withdraw_from_tournament() must run inside transaction.atomic().")
    stage_ids = set(StageEntry.objects.filter(team=team).values_list("stage_id", flat=True))
    list(Stage.objects.select_for_update().filter(pk__in=stage_ids).order_by("pk"))
    entries = list(
        _entries(team).select_for_update(of=("self",)).filter(status=StageEntry.Status.ACTIVE)
    )
    for entry in entries:
        entry.status = StageEntry.Status.WITHDRAWN
        entry.save(update_fields=["status"])
    return entries
