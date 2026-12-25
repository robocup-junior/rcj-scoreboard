"""The placement check: everything a proposed schedule change runs into.

``check`` is the one set of rules for the change itself (``soccer.schedule.changes``), the
calendar's verdict before a drop (``soccer.calendar.moves``) and the shift preview
(``soccer.schedule.ripple``); ``check_slot`` is the part a slot decides on its own, which the
calendar's marks paint. Which kinds a host may confirm, and how loudly, is in
``soccer.schedule.warnings``. ``soccer.schedule.problems`` scans the stored schedule.
"""

from __future__ import annotations

import datetime
from copy import copy
from dataclasses import dataclass

from django.utils import timezone

from core.calendar.hours import tournament_span
from core.models import tournament_tz
from soccer.models import Match
from soccer.referees.conflicts import conflict_of_interest_label
from soccer.schedule import warnings as registry
from soccer.schedule.dependencies import feeder_breaks
from soccer.schedule.occupancy import (
    _day_blocks,
    _grid_for,
    _overlaps,
    _ref_eligible_for_slot,
    lunch_overlaps,
    overlapping,
    soft_overlaps,
    team_clash,
)
from soccer.schedule.timing import effective_match_duration, rest_gap, short_notice_gap
from soccer.schedule.warnings import (
    BEFORE_FEEDERS,
    BLOCKED_PERIOD,
    FIELD_OVERLAP,
    OFF_GRID,
    OUTSIDE_TOURNAMENT_DATES,
    OUTSIDE_WINDOW,
    PLAYED_MATCH,
    REFEREE_CONFLICT,
    REFEREE_OVERLAP,
    SHORT_NOTICE,
    SOFT_BLOCK,
    TEAM_EVENT_OVERLAP,
    TEAM_OVERLAP,
    TEAM_REST,
    TEST_TABLE,
    WRONG_LEAGUE_TABLE,
)


@dataclass(frozen=True)
class Finding:
    """One thing a placement of ``match`` runs into.

    ``kind`` is a ``soccer.schedule.warnings`` kind, or ``None`` for what no confirmation
    accepts. ``details`` are the things ``message`` names (blocks, calendar items) one by one,
    or the team sides, and ``note`` is what the audit entry of a confirmed finding says instead of it.
    """

    match: Match
    kind: str | None
    message: str
    details: tuple[str, ...] = ()
    note: str = ""

    @property
    def line(self) -> str:
        """The message with the match in front (a feeder message names its two matches itself)."""
        return self.message if self.kind == BEFORE_FEEDERS else f"{self.match.code}: {self.message}"


def check(placements, state) -> list[Finding]:
    """Everything the ``placements``, made together, run into, match by match.

    ``state`` is the occupancy without their own matches (``changes.change_state``). Each
    placement is checked against the new slots of the ones before it, which are added to
    ``state``; the feeder order is checked last, with all of them moved.
    """
    found = []
    for placement in placements:
        found += check_slot(placement, state)
        found += _check_change(placement, state)
        state.add_placement(placement)
    return found + _check_feeders(placements, state)


def check_slot(placement, state) -> list[Finding]:
    """What the slot itself runs into: clashes, hours, rest, blocks and calendar items.

    What the match already sat on is not found again: rest and blocked time are looked at when
    its time or length changes, soft blocks and calendar items when it changes table too, and
    a referee's own calendar items also when a referee is added.
    """
    match = placement.match
    found = [Finding(match, kind, message) for kind, message in _clashes(placement, state)]
    retimed = _slot_changes(placement)
    moved = retimed or match.field_id != placement.field.pk
    if retimed and (short := _short_of_rest(placement, state)):
        sides = " and ".join(short)
        who = f"{sides} teams" if len(short) > 1 else f"{sides} team"
        template = match.stage.league.tournament.schedule_template
        message = registry.sentence(TEAM_REST, who=who, minutes=template.rest_threshold_minutes)
        found.append(Finding(match, TEAM_REST, message, (sides,), who))
    if retimed and (blocks := _named(_blocks_at(placement, state))):
        label = ", ".join(blocks)
        message = registry.sentence(BLOCKED_PERIOD, label=label)
        found.append(Finding(match, BLOCKED_PERIOD, message, blocks, label))
    if items := _calendar_items(placement, state, moved=moved):
        what = "; ".join(items)
        message = registry.sentence(TEAM_EVENT_OVERLAP, what=what)
        found.append(Finding(match, TEAM_EVENT_OVERLAP, message, tuple(items), what))
    if moved and (soft := _named(soft_overlaps(match, placement.start, state))):
        label = ", ".join(soft)
        message = registry.sentence(SOFT_BLOCK, label=label)
        found.append(Finding(match, SOFT_BLOCK, message, soft, label))
    return found


def _check_change(placement, state) -> list[Finding]:
    """What depends on the change, not on the slot: a played match, short notice, a test
    table, a start off the league's grid."""
    match, field = placement.match, placement.field
    found = []
    if match.is_played and _changes_record(placement):
        found.append(Finding(match, PLAYED_MATCH, registry.sentence(PLAYED_MATCH)))
    if short_notice(placement):
        message = short_notice_sentence(match)
        found.append(Finding(match, SHORT_NOTICE, message, note=str(placement.start)))
    if field.is_test and field.pk != match.field_id:
        message = registry.sentence(TEST_TABLE, name=field.name)
        found.append(Finding(match, TEST_TABLE, message, note=field.name))
    if label := _off_grid_label(placement, state):
        found.append(Finding(match, OFF_GRID, f"{label}.", note=label))
    return found


def _check_feeders(placements, state) -> list[Finding]:
    """The feeder order with every placement made, on each moved match it involves. The
    matches keep their stored slot: the audit entry still needs it."""
    moved = {p.match.pk: p.match for p in placements if _slot_changes(p)}
    projected = list(state.fixed_matches)
    for placement in placements:
        match = copy(placement.match)
        match.scheduled_start, match.field = placement.start, placement.field
        projected.append(match)
    found = {}
    for match, feeder in feeder_breaks(projected):
        message = f"{match.code} ({feeder.code}): {registry.sentence(BEFORE_FEEDERS)}"
        for pk in {match.pk, feeder.pk} & moved.keys():
            found[pk, message] = Finding(moved[pk], BEFORE_FEEDERS, message)
    return [found[key] for key in sorted(found)]


def _span(placement):
    return placement.start, placement.start + effective_match_duration(placement.match)


def _sides(match) -> list[tuple[str, int]]:
    sides = (("home", match.home_team_id), ("away", match.away_team_id))
    return [(side, team_id) for side, team_id in sides if team_id is not None]


def _clashes(placement, state) -> list[tuple[str | None, str]]:
    """``(kind, message)`` per hard conflict, the match's own referees included."""
    match, pitch = placement.match, placement.field
    start, end = _span(placement)
    if end <= start:
        return [(None, "Match duration must be positive.")]
    league = match.stage.league
    tournament = league.tournament
    problems = []
    if not match.is_reschedulable:
        problems.append((None, "Only scheduled or played, non-bye matches can be rescheduled."))
    if all(field.pk != pitch.pk for field, _windows in state.eligible_fields):
        problems.append((None, "Choose a field in this tournament."))
    else:
        # Asked when the match comes onto the table: a match already there was confirmed (or
        # put there before the table stopped serving its league).
        leagues = {served.pk: served.abbrev for served in pitch.leagues.all()}
        if leagues and league.pk not in leagues and pitch.pk != match.field_id:
            message = registry.sentence(
                WRONG_LEAGUE_TABLE,
                table=pitch.name,
                league=league.abbrev,
                serves=", ".join(sorted(leagues.values())),
            )
            problems.append((WRONG_LEAGUE_TABLE, message))
        if notice := closed_notice(state.hours, pitch, league, start, end):
            problems.append((OUTSIDE_WINDOW, notice))
    first, last = tournament_span(tournament)
    if start < first or end > last:
        message = registry.sentence(
            OUTSIDE_TOURNAMENT_DATES,
            first=f"{tournament.start_date:%a %-d %b}",
            last=f"{tournament.end_date:%a %-d %b}",
            zone=tournament.timezone,
        )
        problems.append((OUTSIDE_TOURNAMENT_DATES, message))
    if _overlaps(start, end, state.field_occupancy.get(pitch.pk, [])):
        problems.append((FIELD_OVERLAP, registry.sentence(FIELD_OVERLAP)))
    for side, team_id in _sides(match):
        if _overlaps(start, end, state.team_occupancy.get(team_id, [])):
            problems.append((TEAM_OVERLAP, registry.sentence(TEAM_OVERLAP, side=side)))
    seen = set()
    # A conflicted referee already on the match was confirmed on the match page: keep them.
    assigned = {row.referee_id for row in match.match_referees.all()}
    for ref, _role in placement.assignments:
        if ref.pk in seen:
            problems.append((None, "A referee may only appear once on a match."))
        seen.add(ref.pk)
        confirmed = ref.pk in assigned
        conflict = conflict_of_interest_label(match, state.ref_team_conflicts.get(ref.pk, ()))
        if ref.tournament_id == tournament.pk and conflict and not confirmed:
            message = registry.sentence(REFEREE_CONFLICT, referee=ref, conflict=conflict)
            problems.append((REFEREE_CONFLICT, message))
        elif ref.tournament_id != tournament.pk or not _ref_eligible_for_slot(
            ref, match, start, end - start, state, ignore_conflicts=confirmed
        ):
            problems.append((REFEREE_OVERLAP, registry.sentence(REFEREE_OVERLAP, referee=ref)))
    return problems


def closed_notice(hours, pitch, league, start, end) -> str | None:
    """Why ``pitch`` cannot hold ``[start, end)`` for ``league``: the ``OUTSIDE_WINDOW``
    sentence with the table's hours that day, or ``None`` when it can.

    The hours are the table's effective hours (``core.calendar.hours``) inside the league's own
    hours. A table with no hours at all (no windows, no league hours) is not set up yet and may
    be scheduled by hand at any time.
    """
    if not hours.limits(pitch):
        return None
    windows = hours.spans(pitch, league)
    if any(opens <= start and end <= closes for opens, closes in windows):
        return None
    return registry.sentence(OUTSIDE_WINDOW) + _open_hours_hint(hours, pitch, windows, start)


def _open_hours_hint(hours, pitch, windows, start) -> str:
    """ " Table 1 is open Sat 14 Mar 09:20-12:40 (Europe/Berlin)." for the day of ``start``,
    with the ceremony that cut the hours when one did."""
    tz = tournament_tz(hours.tournament)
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


def _short_of_rest(placement, state) -> list[str]:
    """The sides ("home", "away") left with less than the league's rest around the slot. An
    overlap is a clash, not a short rest."""
    span, gap = _span(placement), rest_gap(placement.match.stage.league)
    return [
        side
        for side, team_id in _sides(placement.match)
        if any(
            team_clash(span, other, gap) == TEAM_REST
            for other in state.team_occupancy.get(team_id, [])
        )
    ]


def _blocks_at(placement, state) -> list:
    """The blocked periods that apply to the match's league and overlap its slot."""
    start, end = _span(placement)
    league_id = placement.match.stage.league_id
    return [b for b in state.blocks if b.applies_to(league_id) and b.overlaps(start, end)]


def _named(blocks) -> tuple[str, ...]:
    """Each block with its times (block times are in the tournament's zone)."""
    return tuple(f"{b.name} ({b.start:%H:%M}-{b.end:%H:%M %Z})" for b in blocks)


def _calendar_items(placement, state, *, moved) -> list[str]:
    """The calendar items in the way: of a team, on the table, across it (lunch), and the ones
    a referee of the match runs. A warning, not a refusal: hosts sometimes put a match over an
    interview on purpose."""
    match, field = placement.match, placement.field
    start, end = _span(placement)
    tz = tournament_tz(match.stage.league.tournament)

    def times(starts, ends):
        return f"({starts.astimezone(tz):%H:%M}-{ends.astimezone(tz):%H:%M %Z})"

    found = []
    if moved:
        for side, team_id in _sides(match):
            for s, e, name in overlapping(start, end, state.team_events.get(team_id, ())):
                found.append(f"the {side} team is in {name} {times(s, e)}")
        for s, e, name in overlapping(start, end, state.field_events.get(field.pk, ())):
            found.append(f"{field.name} is held by {name} {times(s, e)}")
        found += [f"Lunch {times(s, e)}" for s, e in lunch_overlaps(match, start, state)]
    assigned = {row.referee_id for row in match.match_referees.all()}
    if moved or any(ref.pk not in assigned for ref, _role in placement.assignments):
        for ref, _role in placement.assignments:
            for s, e, name in overlapping(start, end, state.ref_events.get(ref.pk, ())):
                found.append(f"{ref} runs {name} {times(s, e)}")
    return found


def _slot_changes(placement) -> bool:
    """Whether the placement moves the match, changes its length, or places it first."""
    match = placement.match
    if match.scheduled_start is None or match.scheduled_start != placement.start:
        return True
    return getattr(match, "previous_duration", match.duration) != match.duration


def _changes_record(placement) -> bool:
    """Whether the time, the table or the referees on record change."""
    match = placement.match
    current = {row.referee_id for row in match.match_referees.all()}
    return (
        _slot_changes(placement)
        or match.field_id != placement.field.pk
        or current != {ref.pk for ref, _role in placement.assignments}
    )


def short_notice(placement) -> bool:
    """The match is placed or moved to start less than the short-notice setting
    (``ScheduleTemplate.short_notice_minutes``) from now.

    A start already in the past is not "short notice": it is a late record, not a surprise
    for the teams.
    """
    threshold = short_notice_gap(placement.match.stage.league)
    if threshold <= datetime.timedelta(0) or not _slot_changes(placement):
        return False
    now = timezone.now()
    return now <= placement.start < now + threshold


def short_notice_sentence(match) -> str:
    minutes = match.stage.league.tournament.schedule_template.short_notice_minutes
    return registry.sentence(SHORT_NOTICE, minutes=minutes)


def _off_grid_label(placement, state) -> str | None:
    """Why the placement's start is off its league's slot grid that day, if it is.

    ``None`` when it is on the grid, when the start did not change (an off-grid time that is
    already stored stays valid) or when the league has no grid that day (no anchor).
    """
    match = placement.match
    if placement.start == match.scheduled_start:
        return None
    league = match.stage.league
    tz = tournament_tz(league.tournament)
    local = placement.start.astimezone(tz)
    day_start = datetime.datetime.combine(local.date(), datetime.time(), tzinfo=tz)
    grid = _grid_for(league, day_start, state, _day_blocks(league, local.date(), state))
    if grid is None or grid.snap_up(placement.start) == placement.start:
        return None
    return registry.sentence(
        OFF_GRID,
        time=f"{local:%H:%M %Z}",
        league=league.abbrev,
        anchor=f"{grid.anchor.astimezone(tz):%H:%M}",
        minutes=int(grid.step.total_seconds() // 60),
    )
