"""Read-only scan of a tournament's stored schedule for conflicts (#388).

``detect`` lists what is wrong right now: overlaps on a field, for a team or for a referee,
a team with less than its rest between matches, a match in a blocked period (an error) or a soft one (a warning), a pending
match before its feeders. Hand edits (confirmed warnings) and "leave flagged" ripple
choices can leave such rows in a schedule, so the displays use this rather than assuming
a clean schedule.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from itertools import combinations

from core.calendar.busy import holding_matches
from core.calendar.hours import TournamentHours, tournament_days
from core.models import tournament_tz
from core.team_events.models import AVOID, TRY_TO_AVOID
from core.team_events.service import field_event_spans, labelled_events, team_event_spans
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import Match
from soccer.schedule import warnings as registry
from soccer.schedule.timing import effective_match_duration, rest_gap
from soccer.schedule.warnings import (
    BEFORE_FEEDERS,
    BLOCKED_PERIOD,
    FIELD_EVENT_OVERLAP,
    FIELD_OVERLAP,
    OUTSIDE_WINDOW,
    REFEREE_OVERLAP,
    SOFT_BLOCK,
    TEAM_EVENT_OVERLAP,
    TEAM_OVERLAP,
    TEAM_REST,
)

#: Problems a host may live with; everything else is an error.
WARNING_KINDS = frozenset({SOFT_BLOCK, TEAM_EVENT_OVERLAP})


@dataclass(frozen=True)
class Problem:
    kind: str
    match: Match
    other: Match | None
    detail: str
    # The event block behind a BLOCKED_PERIOD / SOFT_BLOCK problem.
    block_id: int | None = None

    @property
    def severity(self) -> str:
        """``"warning"`` for a soft block or an event in the match's way (avoided, allowed), else
        ``"error"``."""
        return "warning" if self.kind in WARNING_KINDS else "error"


def _span(match):
    return match.scheduled_start, match.scheduled_start + effective_match_duration(match)


def _overlap(a, b) -> bool:
    (a_start, a_end), (b_start, b_end) = _span(a), _span(b)
    return a_start < b_end and b_start < a_end


def _candidate_pairs(matches) -> list[tuple[int, int]]:
    """Index pairs ``(i, j)``, ``i < j``, of matches that share a field, a team or a referee:
    the only pairs that can overlap or crowd each other, in the order ``combinations`` gave."""
    groups: dict[tuple[str, int], list[int]] = {}
    for index, match in enumerate(matches):
        if match.field_id is not None:
            groups.setdefault(("field", match.field_id), []).append(index)
        for team_id in {match.home_team_id, match.away_team_id} - {None}:
            groups.setdefault(("team", team_id), []).append(index)
        for referee_id in {row.referee_id for row in match.match_referees.all()}:
            groups.setdefault(("referee", referee_id), []).append(index)
    return sorted({pair for group in groups.values() for pair in combinations(group, 2)})


def detect(tournament, stage=None) -> list[Problem]:
    """Every problem in the tournament's scheduled, unplayed and played matches with a time.

    ``stage`` keeps only the problems that involve one of its matches.
    """
    matches = list(
        holding_matches(
            Match.objects.filter(
                stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
            )
        )
        .select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        .prefetch_related("match_referees", "field__availability")
        .order_by("scheduled_start", "pk")
    )
    problems: list[Problem] = []
    in_stage = (lambda m: m.stage_id == stage.pk) if stage is not None else (lambda m: True)
    for i, j in _candidate_pairs(matches):
        first, second = matches[i], matches[j]
        if not (in_stage(first) or in_stage(second)):
            continue
        if (
            first.field_id is not None
            and first.field_id == second.field_id
            and _overlap(first, second)
        ):
            problems.append(
                Problem(
                    FIELD_OVERLAP,
                    first,
                    second,
                    registry.detail(FIELD_OVERLAP),
                )
            )
        teams = {first.home_team_id, first.away_team_id} & {
            second.home_team_id,
            second.away_team_id,
        }
        teams.discard(None)
        if teams:
            if _overlap(first, second):
                problems.append(Problem(TEAM_OVERLAP, first, second, registry.detail(TEAM_OVERLAP)))
            else:
                gap = rest_gap(first.stage.league)
                earlier, later = sorted((first, second), key=lambda m: m.scheduled_start)
                if gap and later.scheduled_start - _span(earlier)[1] < gap:
                    problems.append(
                        Problem(
                            TEAM_REST,
                            later,
                            earlier,
                            registry.detail(TEAM_REST),
                        )
                    )
        refs = {r.referee_id for r in first.match_referees.all()} & {
            r.referee_id for r in second.match_referees.all()
        }
        if refs and _overlap(first, second):
            problems.append(
                Problem(REFEREE_OVERLAP, first, second, registry.detail(REFEREE_OVERLAP))
            )
    problems += _outside_window(tournament, matches)
    problems += _event_overlaps(tournament, matches)
    problems += _blocked(tournament, matches)
    problems += _before_feeders(matches)
    return [p for p in problems if in_stage(p.match) or (p.other is not None and in_stage(p.other))]


def _outside_window(tournament, matches) -> list[Problem]:
    return [
        Problem(OUTSIDE_WINDOW, match, None, registry.detail(OUTSIDE_WINDOW))
        for match, _notice in _outside_hours(tournament, matches)
    ]


def outside_hours(tournament, matches=None) -> list[tuple[Match, str]]:
    """``(match, notice)`` for each match still to be played whose table is closed for part of
    its slot (SSC-038): the calendar flags it and the to-do list asks to move it. The notice is the
    hand edit's ``OUTSIDE_WINDOW`` sentence with the table's hours that day and why they open late
    or close early. ``matches`` (with ``field`` and ``stage__league`` loaded) default to the
    tournament's."""
    if matches is None:
        matches = (
            Match.objects.filter(
                stage__league__tournament=tournament,
                status=Match.Status.SCHEDULED,
                scheduled_start__isnull=False,
                field__isnull=False,
                is_bye=False,
            )
            .select_related(
                "field",
                "stage__league__tournament__schedule_template",
                "stage__league__schedule_overrides",
            )
            .order_by("scheduled_start", "pk")
        )
    todo = [
        m
        for m in matches
        if m.status == Match.Status.SCHEDULED and m.scheduled_start and m.field_id
    ]
    return _outside_hours(tournament, todo)


def _outside_hours(tournament, matches) -> list[tuple[Match, str]]:
    """``(match, notice)`` per match on a table whose hours do not hold the whole slot.

    The hours are the table's effective hours (``core.calendar.hours``) inside the match league's own
    hours (the placement clip). A table with no hours at all (no windows, no league hours) is
    "unconfigured" and allowed (hand-scheduled), as in ``placement_conflicts``.
    """
    from soccer.schedule.slot_checks import open_hours_hint

    tz = tournament_tz(tournament)
    placed = [m for m in matches if m.field is not None]
    if not placed:
        return []
    hours = TournamentHours(tournament, {m.field_id: m.field for m in placed}.values())
    days = tournament_days(tournament)
    found = []
    for match in placed:
        if not any(
            hours.decided(match.field, day) or hours.windows(match.field, day) for day in days
        ):
            continue
        windows = [
            (
                datetime.datetime.combine(day, a, tzinfo=tz),
                datetime.datetime.combine(day, b, tzinfo=tz),
            )
            for day in days
            for a, b in hours.placement(match.field, match.stage.league, day)
        ]
        start, end = _span(match)
        if not any(ws <= start and end <= we for ws, we in windows):
            notice = registry.sentence(OUTSIDE_WINDOW) + open_hours_hint(
                hours, match.field, windows, start
            )
            found.append((match, notice))
    return found


def _event_overlaps(tournament, matches) -> list[Problem]:
    """A match at the same time as a team event of one of its teams, or on a table an event holds."""
    team_spans = team_event_spans(tournament)
    field_spans = field_event_spans(tournament)
    found = []
    for match in matches:
        start, end = _span(match)
        seen = set()  # an event for both teams of the match is one problem, not two
        for team_id in (match.home_team_id, match.away_team_id):
            for e_start, e_end, name in team_spans.get(team_id, []):
                if start < e_end and e_start < end:
                    if (e_start, e_end, name) in seen:
                        continue
                    seen.add((e_start, e_end, name))
                    found.append(
                        Problem(
                            TEAM_EVENT_OVERLAP,
                            match,
                            None,
                            registry.detail(TEAM_EVENT_OVERLAP, label=name),
                        )
                    )
        for e_start, e_end, name in field_spans.get(match.field_id, []):
            if start < e_end and e_start < end:
                found.append(
                    Problem(
                        FIELD_EVENT_OVERLAP,
                        match,
                        None,
                        registry.detail(FIELD_EVENT_OVERLAP, label=name),
                    )
                )
    return found


def _blocked(tournament, matches) -> list[Problem]:
    rows = [
        *((e, lg, False) for e, lg in labelled_events(tournament, AVOID)),
        *((e, lg, True) for e, lg in labelled_events(tournament, TRY_TO_AVOID)),
    ]
    found = []
    for match in matches:
        start, end = _span(match)
        for block, league_id, soft in rows:
            if league_id is not None and league_id != match.stage.league_id:
                continue
            if start < block.ends_at and block.starts_at < end:
                kind = SOFT_BLOCK if soft else BLOCKED_PERIOD
                found.append(
                    Problem(
                        kind,
                        match,
                        None,
                        registry.detail(kind, label=block.name),
                        block_id=block.pk,
                    )
                )
    return found


def _before_feeders(matches) -> list[Problem]:
    by_code = {m.code: m for m in matches}
    found = []
    for match in matches:
        for placeholder in (match.home_placeholder, match.away_placeholder):
            for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX):
                if placeholder.startswith(prefix):
                    feeder = by_code.get(placeholder.removeprefix(prefix))
                    if feeder is not None and match.scheduled_start < _span(feeder)[1]:
                        found.append(
                            Problem(
                                BEFORE_FEEDERS,
                                match,
                                feeder,
                                registry.detail(BEFORE_FEEDERS),
                            )
                        )
    return found


def team_clashes(tournament) -> list[Problem]:
    """A team in two matches at once (``TEAM_OVERLAP``) or with less than its rest between them
    (``TEAM_REST``): one problem per pair, on the later match, with the earlier as ``other``.

    Only matches still to be played count: a finished one cannot be moved.

    Cheaper than ``detect`` (it groups matches by team instead of comparing every pair), for
    the clash notices and the to-do list (``soccer.schedule.clash_notices``).
    """
    matches = list(
        Match.objects.filter(
            stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
        )
        .filter(status=Match.Status.SCHEDULED)
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
        )
        .order_by("scheduled_start", "pk")
    )
    # No schedule settings yet: no rest rule, only overlaps. (Read through the joined rows: no
    # extra query.)
    template = (
        getattr(matches[0].stage.league.tournament, "schedule_template", None) if matches else None
    )
    gap = rest_gap(matches[0].stage.league) if template is not None else datetime.timedelta(0)
    by_team: dict[int, list[Match]] = {}
    for match in matches:
        for team_id in {match.home_team_id, match.away_team_id} - {None}:
            by_team.setdefault(team_id, []).append(match)
    found: dict[tuple[int, int], Problem] = {}
    for _team_id, rows in sorted(by_team.items()):
        for index, first in enumerate(rows):
            end = _span(first)[1]
            for second in rows[index + 1 :]:
                if second.scheduled_start >= end + gap:
                    break
                kind = TEAM_OVERLAP if second.scheduled_start < end else TEAM_REST
                # Two teams that meet twice are one clash, not two.
                found.setdefault(
                    (first.pk, second.pk), Problem(kind, second, first, registry.detail(kind))
                )
    return list(found.values())
