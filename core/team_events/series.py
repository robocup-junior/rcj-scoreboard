"""Team events: the series generator (one slot per team, all created or none)."""

from __future__ import annotations

import datetime
import uuid
import zoneinfo
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction

from core.activity.audit import log_change
from core.archive import lock_tournament
from core.models import Team, Tournament
from core.team_events.models import TeamEvent
from core.team_events.overlaps import overlap_warnings
from core.team_events.service import (
    EventWarning,
    Probe,
    TeamEventError,
    TeamEventNeedsConfirmation,
)
from core.team_events.writes import _confirmation_note


@dataclass
class SeriesPlan:
    slots: list[tuple[Team, datetime.datetime, datetime.datetime]] = field(default_factory=list)
    warnings: dict[int, list[EventWarning]] = field(default_factory=dict)

    @property
    def flat_warnings(self) -> list[EventWarning]:
        return [w for index in sorted(self.warnings) for w in self.warnings[index]]


def plan_series(
    tournament,
    teams: list[Team],
    *,
    start,
    slot_minutes: int,
    gap_minutes: int = 0,
    field=None,
    staff_referees=(),
    staff_users=(),
) -> SeriesPlan:
    """One slot per team, ``slot_minutes`` long and ``slot_minutes + gap_minutes`` apart.

    Real elapsed time: a slot across a daylight-saving change is still that many minutes.
    """
    if slot_minutes < 1:
        raise TeamEventError(["A slot must be at least a minute long."])
    utc = datetime.UTC
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    begin = start.astimezone(utc)
    plan = SeriesPlan()
    for index, team in enumerate(teams):
        slot_start = begin + datetime.timedelta(minutes=index * (slot_minutes + gap_minutes))
        slot_end = slot_start + datetime.timedelta(minutes=slot_minutes)
        plan.slots.append((team, slot_start.astimezone(tz), slot_end.astimezone(tz)))
    probes = [
        Probe(
            key=index,
            starts_at=s,
            ends_at=e,
            team_ids=frozenset({team.pk}),
            field_ids=frozenset([field.pk]) if field else frozenset(),
            staff_referee_ids=frozenset(r.pk for r in staff_referees),
            staff_user_ids=frozenset(u.pk for u in staff_users),
        )
        for index, (team, s, e) in enumerate(plan.slots)
    ]
    plan.warnings = {k: v for k, v in overlap_warnings(tournament, probes).items() if v}
    return plan


def create_series(
    tournament: Tournament,
    teams: list[Team],
    *,
    name: str,
    kind: str,
    start,
    slot_minutes: int,
    gap_minutes: int = 0,
    place: str = "",
    field=None,
    staff: str = "",
    staff_referees=(),
    staff_users=(),
    confirm: bool = False,
) -> list[TeamEvent]:
    """Create one draft event per team, sharing a ``series`` id. All or none."""
    with transaction.atomic():
        lock_tournament(tournament.pk)
        if not teams:
            raise TeamEventError(["Choose at least one team."])
        for team in teams:
            if team.league.tournament_id != tournament.pk:
                raise TeamEventError(["A team outside this tournament cannot be added."])
        if field is not None and field.tournament_id != tournament.pk:
            raise TeamEventError(["Choose a field of this tournament."])
        for ref in staff_referees:
            if ref.tournament_id != tournament.pk:
                raise TeamEventError(["A referee outside this tournament cannot be added."])
        plan = plan_series(
            tournament,
            teams,
            start=start,
            slot_minutes=slot_minutes,
            gap_minutes=gap_minutes,
            field=field,
            staff_referees=staff_referees,
            staff_users=staff_users,
        )
        if plan.warnings and not confirm:
            raise TeamEventNeedsConfirmation(plan.flat_warnings)
        series = str(uuid.uuid4())
        created = []
        for index, (team, slot_start, slot_end) in enumerate(plan.slots):
            event = TeamEvent(
                tournament=tournament,
                name=f"{name}: {team.name}"[:120],
                kind=kind,
                starts_at=slot_start,
                ends_at=slot_end,
                place=place,
                staff=staff,
                series=series,
            )
            event.full_clean(exclude=["external_ref"])
            event.save()
            event.teams.set([team])
            if field is not None:
                event.fields.set([field])
            if staff_referees:
                event.staff_referees.set(staff_referees)
            if staff_users:
                event.staff_users.set(staff_users)
            if index in plan.warnings:
                log_change(
                    event,
                    action=LogEntry.Action.UPDATE,
                    changes={
                        "confirmed_overlap": ["", _confirmation_note(plan.warnings[index])],
                    },
                )
            created.append(event)
        return created
