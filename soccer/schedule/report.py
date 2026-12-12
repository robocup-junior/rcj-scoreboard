"""What auto-place reports: the placements it plans and the matches it leaves unplaced."""

from __future__ import annotations

import datetime
import enum
from dataclasses import dataclass, field
from typing import TypedDict

from core.models import Field
from soccer.models import Match, MatchReferee, Referee


class UnplacedReason(enum.Enum):
    # Kept for stored reports: a match whose teams are not known yet is "pairing pending" and
    # is placed like any other (#378), so auto-place no longer reports it.
    TEAMS_NOT_RESOLVED = "teams_not_resolved"
    NO_VALID_SLOT = "no_valid_slot"
    INSUFFICIENT_REFEREES = "insufficient_referees"
    # An earlier round / feeder match / seed stage still has no time, so the floor is unknown.
    WAITS_FOR_SCHEDULE = "waits_for_schedule"
    # Placeable only by giving a team less than the rest between its matches; the host decides.
    TEAM_REST = "team_rest"
    # Placeable only by overlapping a team event (an interview, a presentation) or a table an
    # event holds; the host decides (#435).
    TEAM_EVENT = "team_event"


class InsufficientRefereesDetail(TypedDict):
    available: int
    required: int
    attempted_start_iso: str
    attempted_field_id: int
    attempted_field_name: str


@dataclass(frozen=True)
class Unplaced:
    match: Match
    reason: UnplacedReason
    detail: dict | InsufficientRefereesDetail = field(default_factory=dict)


@dataclass(frozen=True)
class PlannedPlacement:
    match: Match
    start: datetime.datetime
    field: Field
    assignments: list[tuple[Referee, MatchReferee.Role]]
    # Referees the stage asked for; fewer ``assignments`` means the match is understaffed.
    required: int = 0
    # What a host should know: "placed in a soft block: Lunch meeting" (second pass, #411).
    warnings: tuple[str, ...] = ()
    # Referees a hand change adds are pinned; a machine pick (rest clashes) is not.
    pin_new: bool = True

    @property
    def understaffed(self) -> bool:
        return len(self.assignments) < self.required


@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]
    placed: list[PlannedPlacement] = field(default_factory=list)
    # Evaluated before persistence changes the match's original slot.
    short_notice: list[PlannedPlacement] = field(default_factory=list)
    # Who has no free meal slot in a lunch window after this run ("Name · Sat: ...").
    lunch_missed: list[str] = field(default_factory=list)
    # Event overlaps the run accepted (a match in a lunch window), flagged amber like the ripple.
    event_overlaps: list[str] = field(default_factory=list)
    # Events the run kept a match clear of (an event moved it later).
    event_notes: list[str] = field(default_factory=list)
    # ``(referee name, matches in the tournament after this run)`` for the referees used.
    referee_loads: list[tuple[str, int]] = field(default_factory=list)

    @property
    def understaffed(self) -> list[PlannedPlacement]:
        return [p for p in self.placed if p.understaffed]
