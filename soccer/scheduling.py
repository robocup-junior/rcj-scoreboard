"""Greedy auto-placement of a stage's unscheduled matches onto fields and referees."""

from __future__ import annotations

import datetime
import enum
import logging
import zoneinfo
from dataclasses import dataclass, field
from typing import Literal, TypedDict

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from core.activity.audit import created_changes, log_bulk, updated_changes
from core.archive import TournamentArchived, lock_tournament
from core.calendar.hours import TournamentHours, tournament_days
from core.models import Field, Stage, TeamEvent, User
from core.numbering import natural_name_key
from core.team_events.models import AVOID, TRY_TO_AVOID, VENUE_KINDS
from core.team_events.service import (
    field_event_spans,
    labelled_events,
    staff_event_spans,
    team_event_spans,
    venue_events,
)
from soccer import warnings as registry
from soccer.breaks import assess, keeps_lunch
from soccer.conflicts import conflicts_for_tournament
from soccer.fixtures.common import actor_context
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.grid import Block, Grid, resolve_anchor
from soccer.importance import ImportanceContext, match_importance
from soccer.models import (
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    FieldAvailability,
    FieldHoursDay,
    Match,
    MatchReferee,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    ScheduleTemplate,
    SoccerStageConfig,
)

logger = logging.getLogger(__name__)

Interval = tuple[datetime.datetime, datetime.datetime]

# Stage types whose later matches depend on earlier results: a Swiss round is paired from
# the previous round, a knockout match is fed by the earlier ones. Round robin is not.
_RESULT_ORDERED_STAGE_TYPES = frozenset({STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM})


@dataclass(frozen=True)
class MatchTiming:
    """``slot_duration`` is what the scheduler reserves; period and half-time drive the live clock."""

    slot_duration: datetime.timedelta
    period_duration: datetime.timedelta
    half_time_duration: datetime.timedelta

    @property
    def play_duration(self) -> datetime.timedelta:
        return self.period_duration * 2


def effective_match_duration(match: Match) -> datetime.timedelta:
    """Resolve the match override, league override, then tournament default."""
    if match.duration is not None:
        return match.duration
    league = match.stage.league
    override = getattr(league, "schedule_overrides", None)
    if override is not None and override.match_duration is not None:
        return override.match_duration
    return league.tournament.schedule_template.default_match_duration


def league_slot(league) -> datetime.timedelta:
    """The league's own slot length: the grid step. A per-match slot never changes it."""
    override = getattr(league, "schedule_overrides", None)
    if override is not None and override.match_duration is not None:
        return override.match_duration
    return league.tournament.schedule_template.default_match_duration


def league_grid_anchor(league, window_starts: list[datetime.time]) -> datetime.time | None:
    override = getattr(league, "schedule_overrides", None)
    return resolve_anchor(
        league_anchor=override.grid_anchor if override is not None else None,
        tournament_anchor=league.tournament.schedule_template.grid_anchor,
        window_starts=window_starts,
    )


def rest_gap(league) -> datetime.timedelta:
    """The least free time a team should get between two matches (0 = off)."""
    return datetime.timedelta(minutes=league.tournament.schedule_template.rest_threshold_minutes)


def short_notice_gap(league) -> datetime.timedelta:
    """How soon from now a created, moved or published item counts as short notice (0 = off)."""
    return datetime.timedelta(minutes=league.tournament.schedule_template.short_notice_minutes)


def effective_match_timing(match: Match) -> MatchTiming:
    template = match.stage.league.tournament.schedule_template
    slot = effective_match_duration(match)
    period, half_time = template.default_period_duration, template.default_half_time_duration
    if slot > datetime.timedelta(0) and period * 2 + half_time > slot:
        # A short per-match override must not advertise a live clock longer than its slot.
        # Whole seconds keep the serialised period and play fields consistent; a zero slot
        # carries no usable override, so the template clock stands.
        period = datetime.timedelta(seconds=max(int(slot.total_seconds() // 2), 1))
        half_time = datetime.timedelta(0)
    return MatchTiming(slot, period, half_time)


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
    # Event overlaps the run accepted (a match in a lunch window) or avoided (an event moved it).
    event_notes: list[str] = field(default_factory=list)
    # ``(referee name, matches in the tournament after this run)`` for the referees used.
    referee_loads: list[tuple[str, int]] = field(default_factory=list)

    @property
    def understaffed(self) -> list[PlannedPlacement]:
        return [p for p in self.placed if p.understaffed]


@dataclass
class SchedulingState:
    """Tournament-wide occupancy snapshot, mutated in memory as matches are placed."""

    template: ScheduleTemplate
    eligible_fields: list[tuple[Field, list[Interval]]]
    hours: TournamentHours
    field_occupancy: dict[int, list[Interval]]
    team_occupancy: dict[int, list[Interval]]
    ref_occupancy: dict[int, list[Interval]]
    active_referees: list[Referee]
    ref_eligible_league_ids: dict[int, list[int]]
    ref_availability: dict[int, list[Interval]]
    # Referee id -> {team id: kinds} of the conflicts the tournament's rules enforce (#382).
    ref_team_conflicts: dict[int, dict[int, frozenset[str]]]
    # Team events (#435): ``(start, end, name)`` per team and per table they hold. Kept apart
    # from the match occupancy: no rest gap is added around an event, and a hand edit over
    # one warns and may be confirmed instead of being refused.
    team_events: dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]] = field(
        default_factory=dict
    )
    field_events: dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]] = field(
        default_factory=dict
    )
    # Events a referee runs (linked on the event): auto-place keeps them off matches then, a
    # hand edit warns.
    ref_events: dict[int, list[tuple[datetime.datetime, datetime.datetime, str]]] = field(
        default_factory=dict
    )
    # Full spans remain for manual warnings/lunch; only pass two omits Try-to-avoid events.
    team_events_without_try: dict | None = None
    field_events_without_try: dict | None = None
    ref_events_without_try: dict | None = None
    has_try_events: bool = False
    # Saved timed rows stay fixed while filling gaps, including dependent rounds/stages.
    fixed_matches: list[Match] = field(default_factory=list)
    # Untimed bracket rows also carry feeder edges between a match and a saved final.
    dependency_matches: list[Match] = field(default_factory=list)
    # Blocked periods of the tournament (all leagues; filter with ``Block.applies_to``).
    blocks: list[Block] = field(default_factory=list)
    # Soft blocks (#411): avoided, but auto-place may use them in a second pass, with a warning.
    # Never part of the grid: they do not restart it.
    soft_blocks: list[Block] = field(default_factory=list)
    # Lunch windows: ``(league_id or None, start, end)``; soft, they only steer placement.
    lunches: list[tuple[int | None, datetime.datetime, datetime.datetime]] = field(
        default_factory=list
    )
    # Match importance (soccer.importance), loaded once per stage and shared by every match.
    importance_ctx: ImportanceContext = field(default_factory=ImportanceContext)

    def add_placement(self, placement: PlannedPlacement) -> None:
        match, field = placement.match, placement.field
        span = (placement.start, placement.start + effective_match_duration(match))
        self.field_occupancy.setdefault(field.id, []).append(span)
        for tid in (match.home_team_id, match.away_team_id):
            if tid is not None:
                self.team_occupancy.setdefault(tid, []).append(span)
        for ref, _role in placement.assignments:
            self.ref_occupancy.setdefault(ref.id, []).append(span)


def team_busy(state, team_id) -> list[Interval]:
    """Every busy interval of a team: its matches and its team events."""
    return state.team_occupancy.get(team_id, []) + [
        (s, e) for s, e, _name in state.team_events.get(team_id, [])
    ]


def _overlaps(start, end, intervals):
    """True if ``[start, end)`` collides with any interval."""
    return any(not (end <= s or start >= e) for s, e in intervals)


def _ref_eligible_for_slot(
    ref: Referee,
    match: Match,
    start,
    duration,
    state,
    *,
    ignore_conflicts=False,
    avoid_own_events=False,
    allow_soft=False,
) -> bool:
    """In-memory mirror of ``MatchReferee.clean``; keep the two in step.

    ``ignore_conflicts`` is for a referee whose conflict was confirmed on assignment.
    ``avoid_own_events`` (auto-place only) also refuses a referee who runs a team event
    then; a hand edit asks to confirm that instead (``team_event_overlaps``).
    """
    if not ref.active:
        return False
    if match.stage.league_id not in state.ref_eligible_league_ids.get(ref.id, ()):
        return False
    end = start + duration
    if not any(ws <= start and we >= end for ws, we in state.ref_availability.get(ref.id, [])):
        return False
    conflicts = () if ignore_conflicts else state.ref_team_conflicts.get(ref.id, ())
    if match.home_team_id in conflicts or match.away_team_id in conflicts:
        return False
    if avoid_own_events and _overlaps(
        start,
        end,
        [
            (s, e)
            for s, e, _name in _pass_events(
                state.ref_events, state.ref_events_without_try, allow_soft
            ).get(ref.id, [])
        ],
    ):
        return False
    return not _overlaps(start, end, state.ref_occupancy.get(ref.id, []))


def _pass_events(all_events, without_try, allow_soft):
    return without_try if allow_soft and without_try is not None else all_events


def field_slot_blockers(start, end, occupancy):
    """Return the end of every occupied span that overlaps ``[start, end)`` on the field."""
    return [
        other_end
        for other_start, other_end in occupancy
        if not (end <= other_start or start >= other_end)
    ]


def _on_day(block: Block, day) -> bool:
    """Does the block touch the local ``day``? A multi-day or overnight block belongs to every
    day it covers, not only the one it starts on."""
    last = max(block.start, block.end - datetime.timedelta(microseconds=1)).date()
    return block.start.date() <= day <= last


def _day_blocks(league, day, state) -> tuple[Block, ...]:
    """The blocked periods that apply to ``league`` on the local ``day``."""
    return tuple(
        block for block in state.blocks if block.applies_to(league.pk) and _on_day(block, day)
    )


def _day_soft_blocks(league, day, state) -> tuple[Block, ...]:
    return tuple(
        block for block in state.soft_blocks if block.applies_to(league.pk) and _on_day(block, day)
    )


def _day_lunch_windows(league, day, state) -> list[Interval]:
    """The lunch windows that apply to ``league`` on the local ``day``."""
    return [
        (start, end)
        for lid, start, end in state.lunches
        if lid in (None, league.pk) and start.date() == day
    ]


def soft_overlaps(match, start, state) -> list[Block]:
    """The soft blocks that apply to the match's league and overlap its slot at ``start``."""
    end = start + effective_match_duration(match)
    return [
        block
        for block in state.soft_blocks
        if block.applies_to(match.stage.league_id) and block.overlaps(start, end)
    ]


def _grid_for(league, window_start, state, blocks=()) -> Grid | None:
    """The league's grid on the local day of ``window_start`` (None when it has no anchor)."""
    day = window_start.date()
    starts = [
        start
        for pitch, _windows in state.eligible_fields
        if not pitch.is_test and league.pk in state.hours.league_ids(pitch)
        for start, _end in state.hours.placement(pitch, league, day)
    ]
    anchor = league_grid_anchor(league, starts)
    if anchor is None:
        return None
    start = datetime.datetime.combine(day, anchor, tzinfo=window_start.tzinfo)
    return Grid(start, league_slot(league), blocks)


def lunch_window(league, day, state) -> Interval | None:
    """The lunch window of ``league`` on the local ``day``: its own block, else the global one."""
    windows = {lid: (s, e) for lid, s, e in state.lunches if s.date() == day}
    return windows.get(league.pk) or windows.get(None)


def lunch_overlaps(match, start, state) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """The lunch windows that apply to the match's league and overlap its slot at ``start``."""
    end = start + effective_match_duration(match)
    league_id = match.stage.league_id
    return [
        (s, e) for lid, s, e in state.lunches if lid in (None, league_id) and start < e and s < end
    ]


def lunch_need(league, window) -> datetime.timedelta:
    """The free gap a lunch asks for: one slot, or the whole block when that is shorter."""
    return min(league_slot(league), window[1] - window[0])


def _keeps_lunch(match, start, state) -> bool:
    """False when the slot takes the last lunch gap of one of the match's teams."""
    league = match.stage.league
    window = lunch_window(league, start.date(), state)
    if window is None:
        return True
    added = (start, start + effective_match_duration(match))
    slot = lunch_need(league, window)
    return all(
        keeps_lunch(team_busy(state, tid), added, window, slot)
        for tid in (match.home_team_id, match.away_team_id)
        if tid is not None
    )


def _steer_for_lunch(match, slot, state, not_before, *, allow_soft=False, referees=()):
    """Prefer one of the next two grid points over a slot that takes a team's last lunch gap.

    Lunch is soft: with no better slot nearby the original one stands.
    """
    if _keeps_lunch(match, slot[0], state):
        return slot
    probe = slot
    for _ in range(2):
        later = _earliest_slot(
            match,
            state,
            not_before=probe[0] + datetime.timedelta(minutes=1),
            allow_soft=allow_soft,
            referees=referees,
        )
        if later is None:
            break
        if not_before is not None and later[0] < not_before:
            break
        if _keeps_lunch(match, later[0], state):
            return later
        probe = later
    return slot


def _round_up_to_minute(dt: datetime.datetime) -> datetime.datetime:
    if dt.second == 0 and dt.microsecond == 0:
        return dt
    return dt.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)


def _earliest_valid_start(
    *,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
    duration: datetime.timedelta,
    field_occupancy_in_window: list[Interval],
    team_occupancy_combined: list[Interval],
    grid: Grid | None = None,
    blocked: list[Interval] | None = None,
) -> datetime.datetime | None:
    """Earliest start in the window clear of field, team and blocked-period blockers.

    On the ``grid`` when there is one, else on whole minutes.
    """
    snap = grid.snap_up if grid is not None else _round_up_to_minute
    start = snap(window_start)
    while start + duration <= window_end:
        end = start + duration
        blockers = field_slot_blockers(start, end, field_occupancy_in_window)
        blockers.extend(te for ts, te in team_occupancy_combined if not (end <= ts or start >= te))
        blockers.extend(be for bs, be in blocked or () if not (end <= bs or start >= be))
        if not blockers:
            return start
        start = snap(max(blockers))
    return None


def _grouped(pairs) -> dict:
    """``(key, value)`` pairs -> ``{key: [values]}``."""
    out: dict = {}
    for key, value in pairs:
        out.setdefault(key, []).append(value)
    return out


def _run_seat_spans(tournament) -> dict[int, list]:
    """``{referee id: [(start, end, "run 12 (Team)"), ...]}``: the Rescue runs a referee judges
    with the account they sign in with (#553). Hard like a match: a person judging a run is busy
    then, as the run move check says from the other side (``rescue.calendar_moves``)."""
    from rescue.models import RescueRun, RunPerson

    referees = _grouped(
        Referee.objects.filter(tournament=tournament, person__user__isnull=False).values_list(
            "person__user_id", "pk"
        )
    )
    if not referees:
        return {}
    seats = (
        RunPerson.objects.filter(
            run__stage__league__tournament=tournament,
            run__start_time__isnull=False,
            user_id__in=referees,
        )
        .exclude(run__status=RescueRun.Status.CANCELLED)
        .select_related("run__team", "run__map", "run__round")
    )
    return _grouped(
        (
            ref_id,
            (
                seat.run.start_time,
                seat.run.start_time + seat.run.length,
                f"run {seat.run.pk} ({seat.run.team.name if seat.run.team_id else 'no team'})",
            ),
        )
        for seat in seats
        for ref_id in referees[seat.user_id]
    )


def _with_run_seats(ref_events: dict, run_seats: dict) -> dict:
    """``staff_event_spans`` plus the runs each referee judges, each list in time order."""
    return {
        ref_id: sorted([*ref_events.get(ref_id, ()), *run_seats.get(ref_id, ())])
        for ref_id in ref_events.keys() | run_seats.keys()
    }


def _span(match) -> Interval:
    return (match.scheduled_start, match.scheduled_start + effective_match_duration(match))


def _load_blocks(tournament, tz, scheduling=AVOID) -> list[Block]:
    """The items whose scheduling is ``scheduling`` (avoid, try) as grid blocks: one per league they
    apply to, or one for every league."""
    blocks = []
    for row, league_id in labelled_events(tournament, scheduling):
        custom = row.custom_start
        blocks.append(
            Block(
                name=row.name,
                league_id=league_id,
                start=row.starts_at.astimezone(tz),
                end=row.ends_at.astimezone(tz),
                grid_after=row.grid_after,
                custom_start=custom.astimezone(tz) if custom else None,
                id=row.pk,
            )
        )
    return blocks


def _placement_windows(hours, pitch, league):
    """Aware placement windows for this league, using the shared hours snapshot."""
    tz = zoneinfo.ZoneInfo(hours.tournament.timezone)
    return [
        (
            datetime.datetime.combine(day, start, tzinfo=tz),
            datetime.datetime.combine(day, end, tzinfo=tz),
        )
        for day in tournament_days(hours.tournament)
        for start, end in hours.placement(pitch, league, day)
    ]


def _build_preload(stage, *, exclude_match_ids=(), include_all_fields=False):
    """Load every tournament-wide fact the fill loop needs in a handful of queries."""
    tournament = stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)

    eligible_fields = []
    pitches = list(
        Field.usable_by(stage.league).prefetch_related("leagues")
        if not include_all_fields
        else tournament.fields.filter(group=Field.Group.SOCCER).prefetch_related("leagues")
    )
    # The hours of a table: its decided days' stored windows, else the leagues' live default
    # (core.calendar.hours), and only inside this league's own hours on the day (the placement clip).
    hours = TournamentHours(tournament, pitches)
    # Table 2 is tried before Table 10; the name order in the database is text order.
    for pitch in sorted(pitches, key=natural_name_key):
        windows = _placement_windows(hours, pitch, stage.league)
        eligible_fields.append((pitch, windows))

    dependency_matches = list(
        Match.objects.filter(stage__league__tournament=tournament, is_bye=False)
        .exclude(pk__in=exclude_match_ids)
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
            "stage__soccer_config",
            "stage_round",
        )
    )
    scheduled = [match for match in dependency_matches if match.scheduled_start is not None]
    assignments = (
        MatchReferee.objects.filter(
            match__stage__league__tournament=tournament, match__scheduled_start__isnull=False
        )
        .exclude(match_id__in=exclude_match_ids)
        .exclude(match__status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "match__stage__league__tournament__schedule_template",
            "match__stage__league__schedule_overrides",
        )
    )
    per_ref = {"referee__tournament": tournament}
    eligibilities = RefereeLeagueEligibility.objects.filter(**per_ref)
    availability = RefereeAvailability.objects.filter(**per_ref)
    team_events = team_event_spans(tournament)
    field_events = field_event_spans(tournament)
    run_seats = _run_seat_spans(tournament)
    ref_events = _with_run_seats(staff_event_spans(tournament), run_seats)
    has_try_events = (
        TeamEvent.objects.filter(
            tournament=tournament, status=TeamEvent.Status.SCHEDULED, scheduling=TRY_TO_AVOID
        )
        .exclude(kind__in=VENUE_KINDS)
        .exists()
    )
    return SchedulingState(
        template=tournament.schedule_template,
        eligible_fields=eligible_fields,
        hours=hours,
        field_occupancy=_grouped(
            (m.field_id, _span(m)) for m in scheduled if m.field_id is not None
        ),
        team_occupancy=_grouped(
            (tid, _span(m))
            for m in scheduled
            for tid in (m.home_team_id, m.away_team_id)
            if tid is not None
        ),
        ref_occupancy=_grouped((mr.referee_id, _span(mr.match)) for mr in assignments),
        active_referees=list(
            Referee.objects.filter(tournament=tournament, active=True).select_related("person")
        ),
        ref_eligible_league_ids=_grouped(eligibilities.values_list("referee_id", "league_id")),
        ref_availability=_grouped(
            (ref_id, (starts, ends))
            for ref_id, starts, ends in availability.values_list(
                "referee_id", "starts_at", "ends_at"
            )
        ),
        ref_team_conflicts=conflicts_for_tournament(tournament),
        team_events=team_events,
        field_events=field_events,
        ref_events=ref_events,
        team_events_without_try=team_event_spans(tournament, include_try=False)
        if has_try_events
        else team_events,
        field_events_without_try=field_event_spans(tournament, include_try=False)
        if has_try_events
        else field_events,
        ref_events_without_try=_with_run_seats(
            staff_event_spans(tournament, include_try=False), run_seats
        )
        if has_try_events
        else ref_events,
        has_try_events=has_try_events,
        fixed_matches=scheduled,
        dependency_matches=dependency_matches,
        blocks=_load_blocks(tournament, tz),
        soft_blocks=_load_blocks(tournament, tz, TRY_TO_AVOID),
        lunches=[
            (league_id, row.starts_at.astimezone(tz), row.ends_at.astimezone(tz))
            for row, league_id in venue_events(tournament, [TeamEvent.Kind.LUNCH])
            if not row.is_info
        ],
    )


def _earliest_slot(
    match,
    state: SchedulingState,
    *,
    not_before=None,
    rest=True,
    events=True,
    allow_soft=False,
    referees=(),
):
    """Earliest ``(start, field)`` across eligible fields, or None.

    A tie goes to the field that comes first in ``state.eligible_fields``: lowest number
    first ("Table 2" before "Table 10"). With ``rest`` a team's matches are widened by the
    league's rest gap, so the match keeps clear of them by that much. ``referees`` are
    retained assignments that must be available; optional new picks do not constrain slots.
    A saved dependent also limits the match's end, with the same gap when ``rest`` is on.
    """
    duration = effective_match_duration(match)
    if any(
        not ref.active or match.stage.league_id not in state.ref_eligible_league_ids.get(ref.pk, ())
        for ref in referees
    ):
        return None
    gap = rest_gap(match.stage.league) if rest else datetime.timedelta(0)
    ceiling = _dependency_ceiling(match, state, rest=rest)
    team_combined = [
        (ts - gap, te + gap)
        for ts, te in state.team_occupancy.get(match.home_team_id, [])
        + state.team_occupancy.get(match.away_team_id, [])
    ]
    if events:
        # An event has no rest gap around it: the team is simply not there.
        team_combined += [
            (ts, te)
            for tid in (match.home_team_id, match.away_team_id)
            for ts, te, _name in _pass_events(
                state.team_events, state.team_events_without_try, allow_soft
            ).get(tid, [])
        ]
    team_combined += [span for ref in referees for span in state.ref_occupancy.get(ref.pk, ())]
    if events:
        team_combined += [
            (start, end)
            for ref in referees
            for start, end, _name in _pass_events(
                state.ref_events, state.ref_events_without_try, allow_soft
            ).get(ref.pk, ())
        ]
    candidates = []
    for rank, (pitch, windows) in enumerate(state.eligible_fields):
        if pitch.is_test:
            continue  # a test table is only ever used by hand
        for ref in referees:
            windows = [
                (
                    max(ws, rs).astimezone(ws.tzinfo),
                    min(we, re).astimezone(ws.tzinfo),
                )
                for ws, we in windows
                for rs, re in state.ref_availability.get(ref.pk, ())
                if max(ws, rs) < min(we, re)
            ]
        for ws, we in windows:
            day_blocks = _day_blocks(match.stage.league, ws.date(), state)
            # Soft blocks keep matches out like blocked ones until a second pass allows them
            # (#411), but never reach the grid: they do not restart it.
            avoided = [(block.start, block.end) for block in day_blocks]
            if not allow_soft:
                avoided += [
                    (block.start, block.end)
                    for block in _day_soft_blocks(match.stage.league, ws.date(), state)
                ]
                # Lunch is a warning event too (W-4): matches stay out of it until the second
                # pass, which may use it with the amber note.
                avoided += _day_lunch_windows(match.stage.league, ws.date(), state)
            start = _earliest_valid_start(
                window_start=max(ws, not_before) if not_before is not None else ws,
                window_end=min(we, ceiling - gap) if ceiling is not None else we,
                duration=duration,
                field_occupancy_in_window=state.field_occupancy.get(pitch.id, [])
                + (
                    [
                        (fs, fe)
                        for fs, fe, _name in _pass_events(
                            state.field_events, state.field_events_without_try, allow_soft
                        ).get(pitch.id, [])
                    ]
                    if events
                    else []
                ),
                team_occupancy_combined=[
                    (ts, te) for ts, te in team_combined if te > ws and ts < we
                ],
                grid=_grid_for(match.stage.league, ws, state, day_blocks),
                blocked=avoided,
            )
            if start is not None:
                candidates.append((start, rank, pitch))
    best = min(candidates, key=lambda c: (c[0], c[1]), default=None)
    return None if best is None else (best[0], best[2])


def match_is_important(match, ctx: ImportanceContext | None = None) -> bool:
    """Matches that decide something get the experienced referees (#388 workload): the one
    importance value of ``soccer.importance`` (knockout, or a league match that can still
    decide who qualifies, unless the host set it by hand)."""
    return match_importance(match, ctx).important


def _pick_referees(match, start, state: SchedulingState, n_referees_per_match, *, allow_soft=False):
    """Keep existing roles and fill up to N with eligible referees, fewest matches first.

    The most experienced new pick is MAIN unless an existing assignment already leads.
    """
    duration = effective_match_duration(match)
    kept = [(row.referee, row.role) for row in match.match_referees.all()]
    kept_ids = {ref.pk for ref, _ in kept}
    eligible = [
        ref
        for ref in state.active_referees
        if ref.pk not in kept_ids
        and _ref_eligible_for_slot(
            ref, match, start, duration, state, avoid_own_events=True, allow_soft=allow_soft
        )
    ]
    important = match_is_important(match, state.importance_ctx)
    window = lunch_window(match.stage.league, start.date(), state)
    added = (start, start + duration)
    slot = lunch_need(match.stage.league, window) if window is not None else None
    eligible.sort(
        key=lambda r: (
            # A referee who would lose their last lunch gap goes after those who keep it.
            window is not None
            and not keeps_lunch(state.ref_occupancy.get(r.id, []), added, window, slot),
            len(state.ref_occupancy.get(r.id, ())),
            r.experience_level is None,
            # Equal counts: the more experienced referee for a match that matters, the less
            # experienced one for the others, so the experienced are free for the big ones.
            -(r.experience_level or 0) if important else (r.experience_level or 0),
            r.person.last_name,
            r.person.first_name,
            r.id,
        )
    )
    picked = eligible[: max(n_referees_per_match - len(kept), 0)]
    # Most experienced leads (unrated last); ``sorted`` is stable, so ties keep pick order.
    main = (
        None
        if any(role == MatchReferee.Role.MAIN for _, role in kept)
        else min(
            picked,
            key=lambda r: (r.experience_level is None, -(r.experience_level or 0)),
            default=None,
        )
    )
    # The lead is listed first, as before.
    assignments = kept + [
        (ref, MatchReferee.Role.MAIN if ref is main else MatchReferee.Role.ASSISTANT)
        for ref in picked
    ]
    return sorted(assignments, key=lambda assignment: assignment[1] != MatchReferee.Role.MAIN)


def _place_match(placement: PlannedPlacement) -> None:
    match = placement.match
    match.scheduled_start = placement.start
    match.field = placement.field
    match.save(update_fields=["scheduled_start", "field"])
    existing = set(match.match_referees.values_list("referee_id", flat=True))
    rows = MatchReferee.objects.bulk_create(
        [
            MatchReferee(match=match, referee=ref, role=role)
            for ref, role in placement.assignments
            if ref.pk not in existing
        ]
    )
    log_bulk(rows, action=LogEntry.Action.CREATE, changes_for=created_changes)


def _stage_team_ends(stage) -> dict:
    """Ends of the stage's placed matches, for ordering (#385).

    ``{team_id: [(sequence, end), ...]}`` per team, ``{("round", index): [end, ...]}`` per
    Swiss round, and ``{"source": [end, ...]}`` for the stage the stage is seeded from.
    """
    ends: dict = {}
    config = SoccerStageConfig.objects.filter(stage=stage).only("seed_source_stage").first()
    if config is not None and config.seed_source_stage_id is not None:
        ends["source"] = [
            _span(m)[1]
            for m in Match.objects.filter(
                stage_id=config.seed_source_stage_id, scheduled_start__isnull=False, is_bye=False
            )
            .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
            .select_related(
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
            )
        ]
    placed = (
        Match.objects.filter(stage=stage, scheduled_start__isnull=False, is_bye=False)
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage_round",
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
        )
    )
    for m in placed:
        _record_team_end(ends, m, m.scheduled_start)
    return ends


def _record_team_end(ends, match, start) -> None:
    end = start + effective_match_duration(match)
    for tid in (match.home_team_id, match.away_team_id):
        if tid is not None:
            ends.setdefault(tid, []).append((match.sequence, end))
    if match.code:
        ends.setdefault(("code", match.code), []).append(end)
    if match.stage_round_id is not None:
        ends.setdefault(("round", match.stage_round.index), []).append(end)


def _feeder_codes(match) -> list[str]:
    """Codes of the matches whose winner or loser fills this match's open sides."""
    return [
        placeholder.removeprefix(prefix)
        for placeholder in (match.home_placeholder, match.away_placeholder)
        for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX)
        if placeholder.startswith(prefix)
    ]


def _dependency_floor(match, ends) -> datetime.datetime | None:
    """When the match may start at the earliest (#385).

    After either team's earlier-sequence matches in the stage (a knockout match's feeders),
    for a Swiss round after every match of the earlier rounds (it is paired from their
    results), and after every match of the stage this stage is seeded from.
    """
    floors = list(ends.get("source", ()))
    floors += [
        end
        for tid in (match.home_team_id, match.away_team_id)
        for sequence, end in ends.get(tid, ())
        if sequence < match.sequence
    ]
    # A knockout match whose side is still "Winner of X": after X (its pairing is pending).
    floors += [end for code in _feeder_codes(match) for end in ends.get(("code", code), ())]
    if match.stage_round_id is not None:
        floors += [
            end
            for key, round_ends in ends.items()
            if isinstance(key, tuple) and key[0] == "round" and key[1] < match.stage_round.index
            for end in round_ends
        ]
    return max(floors, default=None)


def _dependency_ceiling(match, state, *, rest=False) -> datetime.datetime | None:
    """Latest end before saved dependents, reserving untimed knockout games on the path.

    ``rest`` also reserves the gaps after those intervening games. The caller separately
    reserves this match's own outgoing gap, or describes the rest being waived.
    """
    starts = []
    teams = {match.home_team_id, match.away_team_id} - {None}
    for other in state.fixed_matches:
        if other.pk == match.pk or other.stage.stage_type not in _RESULT_ORDERED_STAGE_TYPES:
            continue
        if other.stage_id == match.stage_id:
            feeds = match.code in _feeder_codes(other)
            earlier_round = (
                match.stage_round_id is not None
                and other.stage_round_id is not None
                and match.stage_round.index < other.stage_round.index
            )
            earlier_team_match = match.sequence < other.sequence and teams & {
                other.home_team_id,
                other.away_team_id,
            }
            dependent = feeds or earlier_round or earlier_team_match
        else:
            config = getattr(other.stage, "soccer_config", None)
            dependent = config is not None and config.seed_source_stage_id == match.stage_id
        if dependent:
            starts.append(other.scheduled_start)
    if match.stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        untimed = {
            other.code: other
            for other in state.dependency_matches
            if other.stage_id == match.stage_id and other.scheduled_start is None
        }
        pending = [
            (other, other.scheduled_start, frozenset({other.pk}))
            for other in state.fixed_matches
            if other.stage_id == match.stage_id
        ]
        gap = rest_gap(match.stage.league) if rest else datetime.timedelta(0)
        while pending:
            other, deadline, path = pending.pop()
            for code in _feeder_codes(other):
                if code == match.code:
                    starts.append(deadline)
                elif (feeder := untimed.get(code)) is not None and feeder.pk not in path:
                    pending.append(
                        (
                            feeder,
                            deadline - effective_match_duration(feeder) - gap,
                            path | {feeder.pk},
                        )
                    )
    return min(starts, default=None)


def _unscheduled_source_matches(stage) -> list:
    """Matches of the stage this one is seeded from that could still be given a time (#385).

    Played matches without a time (entered by hand) do not block: their result is known.
    """
    config = SoccerStageConfig.objects.filter(stage=stage).only("seed_source_stage").first()
    if config is None or config.seed_source_stage_id is None:
        return []
    return list(
        Match.objects.filter(
            stage_id=config.seed_source_stage_id,
            status=Match.Status.SCHEDULED,
            scheduled_start__isnull=True,
            is_bye=False,
        ).select_related("stage")
    )


def _waits_for(match, unscheduled, source_unscheduled) -> str | None:
    """What the match must wait for because it has no time yet, or None (#385).

    The floor only knows matches that already have a time; an earlier Swiss round, a feeder
    match or the seed stage that is still unscheduled would let this match be placed first.
    """
    if source_unscheduled:
        return f"stage {source_unscheduled[0].stage.name!r}"
    rounds = [
        other.stage_round.index
        for other in unscheduled
        if match.stage_round_id is not None
        and other.stage_round_id is not None
        and other.stage_round.index < match.stage_round.index
    ]
    if rounds:
        return f"round {min(rounds)}"
    teams = {match.home_team_id, match.away_team_id} - {None}
    feeders = set(_feeder_codes(match))
    for other in unscheduled:
        if other.code in feeders or (
            other.sequence < match.sequence and teams & {other.home_team_id, other.away_team_id}
        ):
            return f"match {other.code}"
    return None


def _event_names_at(match, state, start, pitch) -> list[str]:
    end = start + effective_match_duration(match)
    names = []
    for tid in (match.home_team_id, match.away_team_id):
        names += [n for s, e, n in state.team_events.get(tid, []) if start < e and s < end]
    names += [n for s, e, n in state.field_events.get(pitch.pk, []) if start < e and s < end]
    return list(dict.fromkeys(names))


def _unplaced_without_slot(match, state, not_before, *, referees=(), allow_soft=False) -> Unplaced:
    """No slot at all: say whether a team event or a table an event holds is the reason."""
    ignoring_events = _earliest_slot(
        match, state, not_before=not_before, events=False, referees=referees, allow_soft=allow_soft
    )
    if ignoring_events is None:
        return Unplaced(match=match, reason=UnplacedReason.NO_VALID_SLOT)
    start, pitch = ignoring_events
    names = _event_names_at(match, state, start, pitch)
    return Unplaced(
        match=match,
        reason=UnplacedReason.TEAM_EVENT,
        detail={
            "start_iso": start.isoformat(),
            "field_id": pitch.pk,
            "field_name": pitch.name,
            "events": names,
            "message": f"only fits during a calendar item: {', '.join(names) or 'an unnamed calendar item'} "
            f"({start:%H:%M} on {pitch.name})",
        },
    )


def _attempt_match(
    match, state, n_referees_per_match, *, not_before=None, allow_soft=False
) -> PlannedPlacement | Unplaced:
    """Decide one match without mutating state or the DB.

    ``not_before``: the match may not start earlier (the end of the teams' previous round).
    """
    kept = [row.referee for row in match.match_referees.all()]
    rested_floor = None if not_before is None else not_before + rest_gap(match.stage.league)
    slot = _earliest_slot(
        match, state, not_before=rested_floor, referees=kept, allow_soft=allow_soft
    )
    if slot is None:
        without_rest = _earliest_slot(
            match,
            state,
            not_before=not_before,
            rest=False,
            referees=kept,
            allow_soft=allow_soft,
        )
        if (
            without_rest is None
            and kept
            and _earliest_slot(match, state, not_before=rested_floor, allow_soft=allow_soft) is None
        ):
            # Rest clashes also offers host-confirmed slots that retain an unavailable referee.
            # Keep that offer when rest itself blocks placement, without auto-saving the slot.
            without_rest = _earliest_slot(
                match, state, not_before=not_before, rest=False, allow_soft=allow_soft
            )
        if without_rest is None:
            return _unplaced_without_slot(
                match, state, rested_floor, referees=kept, allow_soft=allow_soft
            )
        # Only breaking a team's rest would place it: the host chooses (#388).
        return Unplaced(
            match=match,
            reason=UnplacedReason.TEAM_REST,
            detail={
                "start_iso": without_rest[0].isoformat(),
                "field_id": without_rest[1].pk,
                "field_name": without_rest[1].name,
                "not_before_iso": not_before.isoformat() if not_before else "",
                "message": f"{registry.get(registry.TEAM_REST).only_fits} "
                f"({without_rest[0]:%H:%M} on {without_rest[1].name})",
            },
        )
    start, field = _steer_for_lunch(
        match, slot, state, rested_floor, referees=kept, allow_soft=allow_soft
    )
    assignments = _pick_referees(match, start, state, n_referees_per_match, allow_soft=allow_soft)
    # A referee may become free after the earliest field slot. Try those finite
    # boundaries rather than giving up or scanning every minute of the event.
    boundaries = sorted(
        {
            boundary
            for intervals in (
                state.ref_availability.values(),
                state.ref_occupancy.values(),
                [[(s, e) for s, e, _name in spans] for spans in state.ref_events.values()],
            )
            for spans in intervals
            for span in spans
            for boundary in span
            if boundary > start
        }
    )
    for boundary in boundaries:
        if len(assignments) >= n_referees_per_match:
            break
        later = _earliest_slot(
            match,
            state,
            not_before=max(boundary, rested_floor) if rested_floor else boundary,
            referees=kept,
            allow_soft=allow_soft,
        )
        if later is None:
            break
        later_start, later_field = later
        later_assignments = _pick_referees(
            match, later_start, state, n_referees_per_match, allow_soft=allow_soft
        )
        if len(later_assignments) >= n_referees_per_match:
            start, field, assignments = later_start, later_field, later_assignments
    # The show must go on: with too few free referees the match is still placed with the ones
    # available (``PlannedPlacement.understaffed``), not left unplaced.
    warning_names = [block.name for block in soft_overlaps(match, start, state)]
    warning_names += _event_names_at(match, state, start, field)
    warning_names += [
        name
        for ref, _role in assignments
        for s, e, name in state.ref_events.get(ref.pk, ())
        if start < e and s < start + effective_match_duration(match)
    ]
    return PlannedPlacement(
        match=match,
        start=start,
        field=field,
        assignments=assignments,
        required=n_referees_per_match,
        warnings=tuple(
            f"scheduled in a Try to avoid calendar item: {name}"
            for name in dict.fromkeys(warning_names)
        ),
    )


# Outcomes a soft block may have caused: the second pass tries them again (#411).
_SOFT_RETRY_REASONS = frozenset(
    {
        UnplacedReason.NO_VALID_SLOT,
        UnplacedReason.WAITS_FOR_SCHEDULE,
        UnplacedReason.TEAM_REST,
        UnplacedReason.TEAM_EVENT,
    }
)


def in_scope_match(round_index) -> Q:
    """The ``match__`` filter for a round-limited run (empty when the whole stage)."""
    return Q(match__stage_round__index=round_index) if round_index is not None else Q()


def _fill(stage, n_referees_per_match, mode, persist, round_index=None) -> AutoplaceReport:
    """``round_index``: only the matches of that round of the stage (W-4); None means the stage."""
    from soccer.schedule_changes import short_notice

    in_scope = Q(stage_round__index=round_index) if round_index is not None else Q()
    if persist and mode == "reset":
        MatchReferee.objects.filter(
            in_scope_match(round_index),
            match__stage=stage,
            match__status=Match.Status.SCHEDULED,
        ).delete()
        scheduled = Match.objects.filter(in_scope, stage=stage, status=Match.Status.SCHEDULED)
        cleared = list(scheduled.filter(Q(scheduled_start__isnull=False) | Q(field__isnull=False)))
        scheduled.update(
            scheduled_start=None, field=None, version=F("version") + 1, updated_at=timezone.now()
        )
        log_bulk(
            cleared,
            action=LogEntry.Action.UPDATE,
            changes_for=lambda match: updated_changes(match, scheduled_start=None, field=None),
        )
    state = _build_preload(stage)
    pending = list(
        Match.objects.filter(
            in_scope, stage=stage, status=Match.Status.SCHEDULED, scheduled_start__isnull=True
        )
        .select_related(
            "stage__league__tournament",
            "stage__league__schedule_overrides",
            "stage_round",
            "home_team",
            "away_team",
        )
        .prefetch_related("match_referees__referee__person")
        .order_by("sequence", "id")
    )
    report = AutoplaceReport(placed_count=0, unplaced=[])
    team_ends = _stage_team_ends(stage)
    # Swiss and knockout stages are ordered by results; round-robin matches are independent.
    ordered = stage.stage_type in _RESULT_ORDERED_STAGE_TYPES
    unscheduled = [m for m in pending if not m.is_bye] if ordered else []
    source_unscheduled = _unscheduled_source_matches(stage) if ordered else []

    def run_pass(batch, *, allow_soft):
        nonlocal unscheduled
        for match in batch:
            if ordered:
                waits = _waits_for(
                    match, [m for m in unscheduled if m.pk != match.pk], source_unscheduled
                )
                if waits is not None:
                    outcome = Unplaced(
                        match=match,
                        reason=UnplacedReason.WAITS_FOR_SCHEDULE,
                        detail={"message": f"waits for {waits} to be scheduled"},
                    )
                else:
                    outcome = None
            else:
                outcome = None
            floor = _dependency_floor(match, team_ends) if ordered else None
            if outcome is None:
                outcome = _attempt_match(
                    match,
                    state,
                    n_referees_per_match,
                    not_before=floor,
                    allow_soft=allow_soft,
                )
            if isinstance(outcome, Unplaced):
                # Dry runs fire on every confirm-page GET, so log them quietly.
                (logger.warning if persist else logger.debug)(
                    "autoplace.unplaced match=%s reason=%s detail=%s dry_run=%s",
                    match.pk,
                    outcome.reason.value,
                    outcome.detail,
                    not persist,
                )
                report.unplaced.append(outcome)
                continue
            report.event_notes += _event_notes(
                match,
                outcome,
                state,
                None if floor is None else floor + rest_gap(match.stage.league),
                allow_soft=allow_soft,
            )
            if short_notice(outcome):
                report.short_notice.append(outcome)
            if persist:
                _place_match(outcome)
            state.add_placement(outcome)
            unscheduled = [m for m in unscheduled if m.pk != match.pk]
            if ordered:
                _record_team_end(team_ends, match, outcome.start)
            report.placed.append(outcome)
            report.placed_count += 1

    run_pass(pending, allow_soft=False)
    if state.soft_blocks or state.lunches or state.has_try_events:
        # Pass 2 (#411): what pass 1 could not place may use a soft block, with a warning.
        retry = {u.match.pk for u in report.unplaced if u.reason in _SOFT_RETRY_REASONS}
        if retry:
            report.unplaced = [u for u in report.unplaced if u.match.pk not in retry]
            run_pass([m for m in pending if m.pk in retry], allow_soft=True)
    report.lunch_missed = _lunch_missed(report, state)
    used = {ref.pk: ref for placed in report.placed for ref, _ in placed.assignments}
    report.referee_loads = sorted(
        ((str(ref), len(state.ref_occupancy.get(pk, ()))) for pk, ref in used.items()),
        key=lambda item: (-item[1], item[0]),
    )
    return report


def _event_notes(match, outcome, state, not_before, *, allow_soft) -> list[str]:
    """What the report says about events for one placement: an overlap it accepted (lunch) or
    an event it kept the match clear of. Nothing is blocked either way."""
    tz = outcome.start.tzinfo
    notes = [
        f"{match.code}: "
        + registry.sentence(
            registry.TEAM_EVENT_OVERLAP,
            what=f"Lunch ({s.astimezone(tz):%H:%M}-{e.astimezone(tz):%H:%M})",
        )
        for s, e in lunch_overlaps(match, outcome.start, state)
    ]
    teams = (match.home_team_id, match.away_team_id)
    if any(state.team_events.get(t) for t in teams) or state.field_events:
        free = _earliest_slot(
            match, state, not_before=not_before, events=False, allow_soft=allow_soft
        )
        if free is not None and free[0] < outcome.start:
            names = _event_names_at(match, state, free[0], free[1])
            if names:
                notes.append(
                    f"{match.code} kept clear of {', '.join(names)} "
                    f"(would have started {free[0].astimezone(tz):%H:%M} on {free[1].name})"
                )
    return notes


class _TeamBusy:
    """``occupancy.get(team_id, [])`` for ``_lunch_missed``, counting team events as busy."""

    def __init__(self, state):
        self.state = state

    def get(self, team_id, default=None):
        return team_busy(self.state, team_id)


def _lunch_missed(report, state) -> list[str]:
    """People in this run's placements left without a free meal slot in their lunch window."""
    seen = {}
    for placed in report.placed:
        league = placed.match.stage.league
        window = lunch_window(league, placed.start.date(), state)
        if window is None:
            continue
        day = placed.start.date()
        people = [
            (("team", match_team.pk), match_team.name, _TeamBusy(state))
            for match_team in (placed.match.home_team, placed.match.away_team)
            if match_team is not None
        ] + [(("referee", ref.pk), str(ref), state.ref_occupancy) for ref, _ in placed.assignments]
        for (kind, pk), name, occupancy in people:
            seen[(kind, pk, day)] = (
                name,
                occupancy.get(pk, []),
                window,
                lunch_need(league, window),
            )
    missed = []
    for (_kind, _pk, day), (name, busy, window, slot) in sorted(
        seen.items(), key=lambda item: (item[0][2], item[1][0])
    ):
        # A lunch block shorter than a slot can only ask for the block's own length.
        lunch = assess(busy, window, slot)
        if lunch.has_lunch:
            continue
        how = (
            "lunch is free only outside the window"
            if lunch.level == 2
            else "no free slot at all around lunch"
        )
        missed.append(f"{name} on {day:%a %d %b}: {how}")
    return missed


def _lock_tournament_rows(stage) -> None:
    """Lock the tournament and its schedule rows; ``TournamentArchived`` if archived."""
    tournament = stage.league.tournament
    # Every schedule mutation shares the tournament lock, including different stages.
    # The archive toggle takes it too: is_archived is re-read on the locked row.
    lock_tournament(tournament.pk)
    for rows in (
        Match.objects.filter(stage__league__tournament=tournament),
        FieldAvailability.objects.filter(field__tournament=tournament),
        FieldHoursDay.objects.filter(field__tournament=tournament),
        RefereeAvailability.objects.filter(referee__tournament=tournament),
    ):
        # Joined filters must not lock Stage/League ancestors: fixture writers
        # already hold those rows before reading the tournament configuration.
        list(rows.select_for_update(of=("self",)).order_by("pk"))


def _run(stage, n_referees_per_match, mode, persist, actor=None, round_index=None):
    log = logger.info if persist else logger.debug
    log(
        "autoplace.start stage=%s tournament=%s mode=%s n_refs=%d actor=%s persist=%s",
        stage.pk,
        stage.league.tournament_id,
        mode,
        n_referees_per_match,
        getattr(actor, "pk", None),
        persist,
    )
    if persist:
        try:
            with transaction.atomic(), actor_context(actor):
                _lock_tournament_rows(stage)
                report = _fill(stage, n_referees_per_match, mode, persist, round_index)
        except TournamentArchived as exc:
            # ValueError is what autoplace's callers already show as a refusal.
            raise ValueError(str(exc)) from exc
    else:
        report = _fill(stage, n_referees_per_match, mode, persist, round_index)
    log(
        "autoplace.end stage=%s placed=%d unplaced=%d persist=%s",
        stage.pk,
        report.placed_count,
        len(report.unplaced),
        persist,
    )
    return report


def _validate_inputs(stage, n_referees_per_match):
    if not isinstance(n_referees_per_match, int) or not 0 <= n_referees_per_match <= 5:
        raise ValueError(
            f"n_referees_per_match must be between 0 and 5, got {n_referees_per_match}"
        )
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    tournament = stage.league.tournament
    try:
        template = tournament.schedule_template
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            f"tournament {tournament.pk} has no ScheduleTemplate; cannot schedule automatically."
        ) from exc
    if not template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")
    try:
        zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"tournament {tournament.pk} has invalid timezone "
            f"{tournament.timezone!r}; cannot schedule automatically."
        ) from exc


def referees_per_match_for(stage: Stage) -> tuple[int, str]:
    """``(count, source)`` auto-place uses for ``stage``; source is ``"stage"`` or ``"tournament"``.

    A stage's own ``SoccerStageConfig.referees_per_match`` wins over the tournament's schedule
    setting.
    """
    config = SoccerStageConfig.objects.filter(stage=stage).only("referees_per_match").first()
    if config is not None and config.referees_per_match is not None:
        return config.referees_per_match, "stage"
    try:
        return stage.league.tournament.schedule_template.referees_per_match, "tournament"
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            "Tournament has no ScheduleTemplate; cannot schedule automatically."
        ) from exc


MAX_REFEREES_PER_MATCH = 5


def referee_staffing_for(stage: Stage) -> tuple[int, int]:
    """``(minimum, maximum)`` referees per match of ``stage`` for the referee planner.

    The minimum is :func:`referees_per_match_for`. The maximum is the stage's own, else the
    tournament's, else one more than the minimum; never above 5 and never below the minimum.
    """
    least = referees_per_match_for(stage)[0]
    config = SoccerStageConfig.objects.filter(stage=stage).only("referees_per_match_max").first()
    most = config.referees_per_match_max if config is not None else None
    if most is None:
        most = stage.league.tournament.schedule_template.referees_per_match_max
    if most is None:
        most = least + 1
    return least, max(least, min(most, MAX_REFEREES_PER_MATCH))


def autoplace_stage(
    stage: Stage,
    *,
    n_referees_per_match: int | None = None,
    mode: Literal["fill", "reset"] = "fill",
    actor: User | None = None,
    round_index: int | None = None,
) -> AutoplaceReport:
    """Place the stage's unscheduled matches; ``reset`` first clears scheduled ones.

    ``round_index`` limits both to one round of the stage (a Swiss stage plans every round
    ahead; the host may want round 1 only).
    """
    if n_referees_per_match is None:
        n_referees_per_match = referees_per_match_for(stage)[0]
    _validate_inputs(stage, n_referees_per_match)
    if mode not in ("fill", "reset"):
        raise ValueError(f"mode must be 'fill' or 'reset', got {mode!r}")
    return _run(
        stage, n_referees_per_match, mode, persist=True, actor=actor, round_index=round_index
    )


def predict_autoplace(
    stage: Stage, *, n_referees_per_match: int | None = None, round_index: int | None = None
) -> AutoplaceReport:
    """Dry run of ``autoplace_stage(mode="fill")``: no writes, locks or audit entries."""
    if n_referees_per_match is None:
        n_referees_per_match = referees_per_match_for(stage)[0]
    _validate_inputs(stage, n_referees_per_match)
    return _run(stage, n_referees_per_match, "fill", persist=False, round_index=round_index)
