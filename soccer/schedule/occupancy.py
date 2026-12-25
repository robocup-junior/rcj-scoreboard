"""The tournament-wide occupancy snapshot auto-place works from, and the slot checks on it."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field, replace

from core.calendar.busy import holds
from core.calendar.hours import TournamentHours
from core.models import Field, PersonAvailability, TeamEvent, tournament_tz
from core.numbering import natural_name_key
from core.team_events.models import AVOID, TRY_TO_AVOID, VENUE_KINDS
from core.team_events.service import (
    event_spans,
    labelled_events,
    lunch_events,
)
from soccer.importance import ImportanceContext
from soccer.models import (
    Match,
    Referee,
    RefereeLeagueEligibility,
    ScheduleTemplate,
)
from soccer.referees.conflicts import conflicts_for_tournament
from soccer.schedule.breaks import keeps_lunch
from soccer.schedule.grid import Block, Grid
from soccer.schedule.report import PlannedPlacement
from soccer.schedule.timing import effective_match_duration, league_grid_anchor, league_slot
from soccer.schedule.warnings import TEAM_OVERLAP, TEAM_REST

Interval = tuple[datetime.datetime, datetime.datetime]
NamedSpan = tuple[datetime.datetime, datetime.datetime, str]


@dataclass(frozen=True)
class Avoid:
    """What a pass of auto-place keeps matches clear of, besides other matches: calendar items
    per team, table and referee, and with ``soft`` the soft blocks and the lunch windows too."""

    team: dict[int, list[Interval]]
    field: dict[int, list[Interval]]
    ref: dict[int, list[Interval]]
    soft: bool

    @classmethod
    def events(cls, team, field, ref, *, soft) -> Avoid:
        """From three maps of named spans (``event_spans``)."""
        return cls(
            *(
                {pk: [(start, end) for start, end, _name in spans] for pk, spans in named.items()}
                for named in (team, field, ref)
            ),
            soft=soft,
        )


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
    # Referee id -> {team id: kinds} of the conflicts the tournament's rules enforce.
    ref_team_conflicts: dict[int, dict[int, frozenset[str]]]
    # Team events: ``(start, end, name)`` per team and per table they hold. Kept apart
    # from the match occupancy: no rest gap is added around an event, and a hand edit over
    # one warns and may be confirmed instead of being refused.
    team_events: dict[int, list[NamedSpan]]
    field_events: dict[int, list[NamedSpan]]
    # Events a referee runs (linked on the event): auto-place keeps them off matches then, a
    # hand edit warns.
    ref_events: dict[int, list[NamedSpan]]
    # What auto-place keeps clear of. The events above stay whole for warnings and lunch.
    avoid: Avoid
    # The same for the second pass: without "Try to avoid" items, soft blocks and lunch. None
    # when there is none of them, so a second pass would find nothing new.
    avoid_second: Avoid | None
    # Saved timed rows stay fixed while filling gaps, including dependent rounds/stages.
    fixed_matches: list[Match] = field(default_factory=list)
    # Untimed bracket rows also carry feeder edges between a match and a saved final.
    dependency_matches: list[Match] = field(default_factory=list)
    # Blocked periods of the tournament (all leagues; filter with ``Block.applies_to``).
    blocks: list[Block] = field(default_factory=list)
    # Soft blocks: avoided, but auto-place may use them in a second pass, with a warning.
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

    # Both share the occupancy with this state: a placement added to one shows in the other.

    def second_pass(self) -> SchedulingState:
        return replace(self, avoid=self.avoid_second)

    def ignoring_events(self) -> SchedulingState:
        """The same pass as if there were no calendar items (soft blocks and lunch stay)."""
        return replace(self, avoid=Avoid({}, {}, {}, soft=self.avoid.soft))


def team_busy(state, team_id) -> list[Interval]:
    """Every busy interval of a team: its matches and its team events."""
    return state.team_occupancy.get(team_id, []) + [
        (s, e) for s, e, _name in state.team_events.get(team_id, [])
    ]


def _overlaps(start, end, intervals):
    """True if ``[start, end)`` collides with any interval."""
    return any(not (end <= s or start >= e) for s, e in intervals)


def overlapping(start, end, spans) -> list:
    """The ``spans`` (``(start, end, ...)``) that collide with ``[start, end)``."""
    return [span for span in spans if start < span[1] and span[0] < end]


def team_clash(span: Interval, other: Interval, gap: datetime.timedelta) -> str | None:
    """What two matches of one team do to each other: ``TEAM_OVERLAP`` when they collide,
    ``TEAM_REST`` with less than ``gap`` between them, else ``None``."""
    free = max(span[0], other[0]) - min(span[1], other[1])
    if free < datetime.timedelta(0):
        return TEAM_OVERLAP
    return TEAM_REST if free < gap else None


def may_officiate(referee, match, start, end, *, windows, leagues, conflicts) -> bool:
    """Whether ``referee`` may take ``match`` in ``[start, end)``, what they are booked for
    apart: active, eligible in its league, inside one of their availability ``windows`` and
    without a conflict with a team. ``MatchReferee.clean`` and
    ``referees.assignments.assignment_warnings`` say the same of one stored row, with the
    reasons in words."""
    return (
        referee.active
        and match.stage.league_id in leagues
        and any(opens <= start and closes >= end for opens, closes in windows)
        and match.home_team_id not in conflicts
        and match.away_team_id not in conflicts
    )


def _ref_eligible_for_slot(
    ref: Referee,
    match: Match,
    start,
    duration,
    state,
    *,
    ignore_conflicts=False,
    avoid_own_events=False,
) -> bool:
    """:func:`may_officiate` on the ``state``'s facts, and free of other matches then.

    ``ignore_conflicts`` is for a referee whose conflict was confirmed on assignment.
    ``avoid_own_events`` (auto-place and the referee planner) also refuses a referee who runs
    a team event then; a hand edit asks to confirm that instead (``slot_checks.check``).
    """
    end = start + duration
    if not may_officiate(
        ref,
        match,
        start,
        end,
        windows=state.ref_availability.get(ref.id, ()),
        leagues=state.ref_eligible_league_ids.get(ref.id, ()),
        conflicts=() if ignore_conflicts else state.ref_team_conflicts.get(ref.id, ()),
    ):
        return False
    if avoid_own_events and _overlaps(start, end, state.avoid.ref.get(ref.id, [])):
        return False
    return not _overlaps(start, end, state.ref_occupancy.get(ref.id, []))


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
    return overlapping(
        start, end, [(s, e) for lid, s, e in state.lunches if lid in (None, league_id)]
    )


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


def _run_seat_spans(tournament, held) -> dict[int, list]:
    """``{referee id: [(start, end, "run 12 (Team)"), ...]}``: the Rescue runs among ``held``
    (``core.calendar.busy.holds``) a referee judges with the account they sign in with.
    Hard like a match: a person judging a run is busy then, as the run move check says from
    the other side (``rescue.calendar_moves``). A run is never on a soccer table (each league
    uses its own group's fields), so only its judges matter here."""
    runs = [hold for hold in held if hold.kind == "run" and hold.user_ids]
    if not runs:
        return {}
    referees = _grouped(
        Referee.objects.filter(tournament=tournament, person__user__isnull=False).values_list(
            "person__user_id", "pk"
        )
    )
    return _grouped(
        (ref_id, (hold.start, hold.end, hold.label))
        for hold in runs
        for user_id in hold.user_ids
        for ref_id in referees.get(user_id, ())
    )


def _with_run_seats(ref_events: dict, run_seats: dict) -> dict:
    """The referees' ``event_spans`` plus the runs each referee judges, each list in time order."""
    return {
        ref_id: sorted([*ref_events.get(ref_id, ()), *run_seats.get(ref_id, ())])
        for ref_id in ref_events.keys() | run_seats.keys()
    }


def referee_event_spans(tournament) -> dict[int, list]:
    """``{referee id: [(start, end, name), ...]}``: what keeps each referee busy besides matches,
    the calendar items they are on and the Rescue runs they judge."""
    held = holds(tournament, everything=True)
    return _with_run_seats(event_spans(tournament, "referee"), _run_seat_spans(tournament, held))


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


def _build_preload(stage, *, exclude_match_ids=(), include_all_fields=False):
    """Load every tournament-wide fact the fill loop needs in a handful of queries."""
    tournament = stage.league.tournament
    tz = tournament_tz(tournament)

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
        eligible_fields.append((pitch, hours.spans(pitch, stage.league)))

    dependency_matches = list(
        Match.objects.holding_a_slot()
        .filter(stage__league__tournament=tournament, is_bye=False)
        .exclude(pk__in=exclude_match_ids)
        .with_timing()
        .select_related("stage__soccer_config", "stage_round")
    )
    scheduled = [match for match in dependency_matches if match.scheduled_start is not None]
    # Who and what is busy (core.calendar.busy, the check every move shares): a match holds its
    # table, its teams and its referees; a run its judges.
    held = holds(tournament, everything=True, exclude_matches=exclude_match_ids)
    games = [hold for hold in held if hold.kind == "match"]
    run_seats = _run_seat_spans(tournament, held)
    per_ref = {"referee__tournament": tournament}
    eligibilities = RefereeLeagueEligibility.objects.filter(**per_ref)
    availability = PersonAvailability.objects.filter(person__referee__tournament=tournament)
    team_events = event_spans(tournament, "team")
    field_events = event_spans(tournament, "field")
    ref_events = _with_run_seats(event_spans(tournament, "referee"), run_seats)
    soft_blocks = _load_blocks(tournament, tz, TRY_TO_AVOID)
    lunches = [
        (league_id, row.starts_at.astimezone(tz), row.ends_at.astimezone(tz))
        for row, league_id in lunch_events(tournament)
    ]
    second = None
    if (
        TeamEvent.objects.filter(
            tournament=tournament, status=TeamEvent.Status.SCHEDULED, scheduling=TRY_TO_AVOID
        )
        .exclude(kind__in=VENUE_KINDS)
        .exists()
    ):
        second = Avoid.events(
            event_spans(tournament, "team", include_try=False),
            event_spans(tournament, "field", include_try=False),
            _with_run_seats(event_spans(tournament, "referee", include_try=False), run_seats),
            soft=False,
        )
    elif soft_blocks or lunches:
        second = Avoid.events(team_events, field_events, ref_events, soft=False)
    return SchedulingState(
        template=tournament.schedule_template,
        eligible_fields=eligible_fields,
        hours=hours,
        field_occupancy=_grouped(
            (hold.location_id, (hold.start, hold.end))
            for hold in games
            if hold.location_id is not None
        ),
        team_occupancy=_grouped(
            (team_id, (hold.start, hold.end)) for hold in games for team_id in hold.team_ids
        ),
        ref_occupancy=_grouped(
            (ref_id, (hold.start, hold.end)) for hold in games for ref_id in hold.referee_ids
        ),
        active_referees=list(
            Referee.objects.filter(tournament=tournament, active=True).select_related("person")
        ),
        ref_eligible_league_ids=_grouped(eligibilities.values_list("referee_id", "league_id")),
        ref_availability=_grouped(
            (ref_id, (starts, ends))
            for ref_id, starts, ends in availability.values_list(
                "person__referee", "starts_at", "ends_at"
            )
        ),
        ref_team_conflicts=conflicts_for_tournament(tournament),
        team_events=team_events,
        field_events=field_events,
        ref_events=ref_events,
        avoid=Avoid.events(team_events, field_events, ref_events, soft=True),
        avoid_second=second,
        fixed_matches=scheduled,
        dependency_matches=dependency_matches,
        blocks=_load_blocks(tournament, tz),
        soft_blocks=soft_blocks,
        lunches=lunches,
    )
