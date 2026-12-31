"""Withdrawing a team from the whole tournament (TM-030): every stage at once.

It does what the per-stage Withdraw does, in each of the team's stages: the active entries
become withdrawn and nothing else changes. No match or run is forfeited, moved or cancelled
and no calendar item is touched; the confirm page lists them for the organizer to decide
(``consequences``), and each stage keeps its open-match to-do until none is left.
"""

from dataclasses import dataclass

from django.db import connection
from django.db.models import Count, Q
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
    #: Whether the tournament sends reminders at all (notifications and reminders switched on).
    reminders_on: bool
    #: The team's items with a reminder still to go out to one of its contacts. Reminders read
    #: the published schedule, so an unpublished cancel or team change still counts.
    reminder_count: int


def _entries(team):
    return StageEntry.objects.filter(team=team).select_related("stage").order_by("stage__order")


def _reminders(team, now) -> tuple[bool, int]:
    """``(reminders_on, reminder_count)`` from the reminder planner's own dry run for each
    contact, so the count follows what it sends: the published schedule, the reminder rules
    and each contact's opt-in."""
    from core.notifications.items import all_items
    from core.notifications.models import NotificationSettings
    from core.notifications.planner import plan_tournament

    tournament = team.league.tournament
    conf = NotificationSettings.for_tournament(tournament)
    if not (conf.enabled and conf.reminders_enabled):
        return False, 0
    keys = {
        item.key
        for item in all_items(tournament)
        if item.scope[0].startswith("team") and item.scope[1] == team.pk
    }
    due = set()
    for email in team.contacts.values_list("email", flat=True).distinct():
        for plan in plan_tournament(tournament, now, only_email=email, dry_run=True, conf=conf):
            due |= {u.item_key for u in plan.upcoming if u.item_key in keys}
    return True, len(due)


def rescue_runs_by_stage(team) -> list[dict]:
    """A Rescue team's runs per stage: ``stage_id``, ``stage__name``, ``total`` and ``open``
    (not started, or running). Rescue stages keep no entries, so the runs are all that ties a
    team to a stage, and the withdrawal page lists them instead."""
    return list(
        RescueRun.objects.filter(team=team)
        .values("stage_id", "stage__name")
        .annotate(total=Count("pk"), open=Count("pk", filter=Q(status__in=RescueRun.OPEN_STATUSES)))
        .order_by("stage__order", "stage_id")
    )


def consequences(team) -> Consequences:
    from core.team_events.display import events_for_team

    entries = list(_entries(team))
    now = timezone.now()
    reminders_on, reminder_count = _reminders(team, now)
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
        reminders_on=reminders_on,
        reminder_count=reminder_count,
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
