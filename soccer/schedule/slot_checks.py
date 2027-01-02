"""What a proposed placement runs into: hard conflicts, rest, blocks, events and the grid."""

from __future__ import annotations

import datetime
import zoneinfo
from copy import copy

from core.calendar.availability import covers
from core.calendar.hours import tournament_days
from soccer.models.referee import conflict_of_interest_label
from soccer.schedule import warnings as registry
from soccer.schedule.occupancy import (
    _day_blocks,
    _grid_for,
    _overlaps,
    _placement_windows,
    _ref_eligible_for_slot,
    field_slot_blockers,
)
from soccer.schedule.timing import effective_match_duration, rest_gap
from soccer.schedule.warnings import (
    BEFORE_FEEDERS,
    FIELD_OVERLAP,
    OFF_GRID,
    OUTSIDE_TOURNAMENT_DATES,
    OUTSIDE_WINDOW,
    REFEREE_CONFLICT,
    REFEREE_HOURS,
    REFEREE_OVERLAP,
    TEAM_OVERLAP,
    WRONG_LEAGUE_TABLE,
)


def open_hours_hint(hours, pitch, windows, start) -> str:
    """ " The field is open Sat 14 Mar 09:20-12:40." for the day of ``start`` (W-9), or ``""``,
    with the ceremony that cut the hours when one did (SSC-039)."""
    tz = zoneinfo.ZoneInfo(hours.tournament.timezone)
    day = start.astimezone(tz).date()
    same_day = sorted((ws, we) for ws, we in windows if ws.astimezone(tz).date() == day)
    if not same_day:
        reasons = hours.cut_reasons(day, None, None)
        hint = f" {pitch.name} has no hours on {day:%a %-d %b}."
        return f"{hint} {reasons}" if reasons else hint
    spans = ", ".join(f"{ws.astimezone(tz):%H:%M}-{we.astimezone(tz):%H:%M}" for ws, we in same_day)
    reasons = hours.cut_reasons(
        day, same_day[0][0].astimezone(tz).time(), same_day[-1][1].astimezone(tz).time()
    )
    hint = f" {pitch.name} is open {day:%a %-d %b} {spans} ({hours.tournament.timezone})."
    return f"{hint} {reasons}" if reasons else hint


def referee_problems(referee, match, start, state) -> list[tuple[str, str]]:
    """``(kind, sentence)`` for why ``referee`` cannot take ``match`` at ``start``: inactive, not
    eligible or on another match, and outside their hours. A conflict of interest is not asked
    about here."""
    duration = effective_match_duration(match)
    if referee.tournament_id != match.stage.league.tournament_id:
        return [(REFEREE_OVERLAP, registry.sentence(REFEREE_OVERLAP, referee=referee))]
    found = []
    if not _ref_eligible_for_slot(
        referee, match, start, duration, state, ignore_conflicts=True, ignore_hours=True
    ):
        found.append((REFEREE_OVERLAP, registry.sentence(REFEREE_OVERLAP, referee=referee)))
    if not covers(state.ref_availability.get(referee.pk, ()), start, start + duration):
        found.append((REFEREE_HOURS, registry.sentence(REFEREE_HOURS, referee=referee)))
    return found


def placement_problems(placement, state, *, allow_unconfigured_field=False):
    """``(kind, message)`` per hard conflict. ``kind`` is a ``schedule_problems`` kind a host may
    accept (field, team or referee overlap, outside a window) or ``None`` for one that never is."""
    match, pitch, start = placement.match, placement.field, placement.start
    duration = effective_match_duration(match)
    end = start + duration
    problems = []
    tournament = match.stage.league.tournament
    if duration <= datetime.timedelta(0):
        return [(None, "Match duration must be positive.")]
    if not match.is_reschedulable:
        problems.append((None, "Only scheduled or played, non-bye matches can be rescheduled."))
    windows = next(
        (windows for field, windows in state.eligible_fields if field.pk == pitch.pk), None
    )
    field_leagues = {league.pk for league in pitch.leagues.all()}
    if windows is None or pitch.tournament_id != tournament.pk:
        problems.append((None, "Choose a field in this tournament."))
    else:
        windows = _placement_windows(state.hours, pitch, match.stage.league)
        configured = any(
            state.hours.decided(pitch, day) or state.hours.windows(pitch, day)
            for day in tournament_days(tournament)
        )
        # Asked when the match comes onto the table: a match already there was confirmed (or
        # put there before the table stopped serving its league), so a time-only change on
        # the same table does not ask again.
        if (
            field_leagues
            and match.stage.league_id not in field_leagues
            and pitch.pk != match.field_id
        ):
            serves = ", ".join(sorted(league.abbrev for league in pitch.leagues.all()))
            problems.append(
                (
                    WRONG_LEAGUE_TABLE,
                    registry.sentence(
                        WRONG_LEAGUE_TABLE,
                        table=pitch.name,
                        league=match.stage.league.abbrev,
                        serves=serves,
                    ),
                )
            )
        if not (allow_unconfigured_field and not configured) and not any(
            ws <= start and end <= we for ws, we in windows
        ):
            problems.append(
                (
                    OUTSIDE_WINDOW,
                    registry.sentence(OUTSIDE_WINDOW)
                    + open_hours_hint(state.hours, pitch, windows, start),
                )
            )
    tournament = match.stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    first = datetime.datetime.combine(tournament.start_date, datetime.time(), tzinfo=tz)
    last = datetime.datetime.combine(
        tournament.end_date + datetime.timedelta(days=1), datetime.time(), tzinfo=tz
    )
    if start < first or end > last:
        problems.append(
            (
                OUTSIDE_TOURNAMENT_DATES,
                registry.sentence(
                    OUTSIDE_TOURNAMENT_DATES,
                    first=f"{tournament.start_date:%a %-d %b}",
                    last=f"{tournament.end_date:%a %-d %b}",
                    zone=tournament.timezone,
                ),
            )
        )
    if field_slot_blockers(start, end, state.field_occupancy.get(pitch.pk, [])):
        problems.append(
            (
                FIELD_OVERLAP,
                registry.sentence(FIELD_OVERLAP),
            )
        )
    for label, team_id in (("Home", match.home_team_id), ("Away", match.away_team_id)):
        if team_id is not None and _overlaps(start, end, state.team_occupancy.get(team_id, [])):
            problems.append(
                (
                    TEAM_OVERLAP,
                    registry.sentence(TEAM_OVERLAP, side=label.lower()),
                )
            )
    seen = set()
    # A conflicted referee already on the match was confirmed on the match page: keep them.
    assigned = {row.referee_id for row in match.match_referees.all()}
    for ref, _ in placement.assignments:
        if ref.pk in seen:
            problems.append((None, "A referee may only appear once on a match."))
        seen.add(ref.pk)
        confirmed = ref.pk in assigned
        conflict = conflict_of_interest_label(match, state.ref_team_conflicts.get(ref.pk, ()))
        if ref.tournament_id == tournament.pk and conflict and not confirmed:
            problems.append(
                (
                    REFEREE_CONFLICT,
                    registry.sentence(REFEREE_CONFLICT, referee=ref, conflict=conflict),
                )
            )
        problems += referee_problems(ref, match, start, state)
    return problems


def blocked_overlaps(placement, state) -> list:
    """The blocked periods that apply to the match's league and overlap its proposed slot."""
    match = placement.match
    end = placement.start + effective_match_duration(match)
    return [
        block
        for block in state.blocks
        if block.applies_to(match.stage.league_id) and block.overlaps(placement.start, end)
    ]


def slot_changes(placement) -> bool:
    """Whether the placement moves the match or changes its slot length (or places it first).

    A re-fielded or re-staffed match keeps its rest as it was, so it is not asked about again.
    """
    match = placement.match
    if match.scheduled_start is None or match.scheduled_start != placement.start:
        return True
    return getattr(match, "previous_duration", match.duration) != match.duration


def soft_blocked_overlaps(placement, state) -> list:
    """The soft blocks ("avoid this time" entries) that overlap the proposed slot."""
    from soccer.schedule.occupancy import soft_overlaps

    return soft_overlaps(placement.match, placement.start, state)


def rest_shortfalls(placement, state) -> list[str]:
    """Teams of the match that would get less than the league's rest around the proposed slot.

    Overlaps are hard errors elsewhere; this is the softer "too close" case, which a host may
    confirm. Names the team and the match it is too close to is not needed: the gap is enough.
    """
    match = placement.match
    gap = rest_gap(match.stage.league)
    if gap <= datetime.timedelta(0):
        return []
    start = placement.start
    end = start + effective_match_duration(match)
    short = []
    for label, team_id in (("Home", match.home_team_id), ("Away", match.away_team_id)):
        if team_id is None:
            continue
        for other_start, other_end in state.team_occupancy.get(team_id, []):
            overlaps = not (end <= other_start or start >= other_end)
            too_close = other_end <= start < other_end + gap or end <= other_start < end + gap
            if not overlaps and too_close:
                short.append(label)
                break
    return short


def team_event_overlaps(placement, state, tz, *, teams_and_table=True, referees=True) -> list[str]:
    """Team events in the way of a proposed slot: a team of the match, or the table, or a
    referee running one.

    A warning, not a refusal: hosts sometimes put a game over an interview on purpose.
    ``teams_and_table=False`` / ``referees=False`` leave that part out (a save that does not
    move the match does not ask about an event it was already sitting on).
    """
    match = placement.match
    start = placement.start
    end = start + effective_match_duration(match)
    found = []
    if teams_and_table:
        for label, team_id in (("Home", match.home_team_id), ("Away", match.away_team_id)):
            for e_start, e_end, name in state.team_events.get(team_id, []):
                if start < e_end and e_start < end:
                    found.append(
                        f"the {label.lower()} team is in {name} ({e_start.astimezone(tz):%H:%M}-"
                        f"{e_end.astimezone(tz):%H:%M %Z})"
                    )
        for e_start, e_end, name in state.field_events.get(placement.field.pk, []):
            if start < e_end and e_start < end:
                found.append(
                    f"{placement.field.name} is held by {name} ({e_start.astimezone(tz):%H:%M}-"
                    f"{e_end.astimezone(tz):%H:%M %Z})"
                )
        # A band across the table (P-C4): a lunch window of the match's league. A warning.
        from soccer.schedule.occupancy import lunch_overlaps

        found += [
            f"Lunch ({s.astimezone(tz):%H:%M}-{e.astimezone(tz):%H:%M %Z})"
            for s, e in lunch_overlaps(match, start, state)
        ]
    if referees:
        for ref, _role in placement.assignments:
            for e_start, e_end, name in state.ref_events.get(ref.pk, []):
                if start < e_end and e_start < end:
                    found.append(
                        f"{ref} runs {name} "
                        f"({e_start.astimezone(tz):%H:%M}-{e_end.astimezone(tz):%H:%M %Z})"
                    )
    return found


def _changes_played_record(placement) -> bool:
    """A played match whose time, table or referees would change (W-3): its result stays, only
    the schedule record changes, and the host is told so with the red confirmation."""
    match = placement.match
    if not match.is_played:
        return False
    return _moves_or_refields(placement) or _staffing_changes(placement) or _unstaffs(placement)


def _unstaffs(placement) -> bool:
    current = {row.referee_id for row in placement.match.match_referees.all()}
    return current != {ref.pk for ref, _role in placement.assignments}


def _moves_or_refields(placement) -> bool:
    """The slot changes, or the match goes to another table: what a team or table event cares about."""
    match = placement.match
    return slot_changes(placement) or match.field_id != placement.field.pk


def _staffing_changes(placement) -> bool:
    """A referee is put on the match who was not on it."""
    match = placement.match
    if match.pk is None:
        return True
    current = {row.referee_id for row in match.match_referees.all()}
    return any(ref.pk not in current for ref, _role in placement.assignments)


def _block_label(block, tz):
    start, end = block.start.astimezone(tz), block.end.astimezone(tz)
    return f"{block.name} ({start:%H:%M}-{end:%H:%M %Z})"


def off_grid_label(placement, state) -> str | None:
    """Why the placement's start is off the slot grid (not a grid point of its league that day), if it is.

    ``None`` when it is on the grid, when the start did not change (an off-grid time that is
    already stored stays valid) or when the league has no grid that day (no anchor).
    """
    match = placement.match
    if placement.start == match.scheduled_start:
        return None
    league = match.stage.league
    tz = zoneinfo.ZoneInfo(league.tournament.timezone)
    local = placement.start.astimezone(tz)
    day_start = datetime.datetime.combine(local.date(), datetime.time(), tzinfo=tz)
    grid = _grid_for(league, day_start, state, _day_blocks(league, local.date(), state))
    if grid is None or grid.snap_up(placement.start) == placement.start:
        return None
    anchor = grid.anchor.astimezone(tz)
    minutes = int(grid.step.total_seconds() // 60)
    return registry.sentence(
        OFF_GRID,
        time=f"{local:%H:%M %Z}",
        league=league.abbrev,
        anchor=f"{anchor:%H:%M}",
        minutes=minutes,
    )


def _feeder_warnings(placements, state) -> dict[int, set[str]]:
    """Check feeder order after every proposed move, without changing the audit before-values."""
    from soccer.schedule.problems import _before_feeders

    moved = {p.match.pk for p in placements if slot_changes(p)}
    projected = list(state.fixed_matches)
    for placement in placements:
        match = copy(placement.match)
        match.scheduled_start, match.field = placement.start, placement.field
        projected.append(match)
    found: dict[int, set[str]] = {}
    for problem in _before_feeders(projected):
        involved = {problem.match.pk, problem.other.pk} & moved
        message = (
            f"{problem.match.code} ({problem.other.code}): {registry.sentence(BEFORE_FEEDERS)}"
        )
        for pk in involved:
            found.setdefault(pk, set()).add(message)
    return found
