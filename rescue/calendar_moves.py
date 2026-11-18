"""Moving a Rescue run on the calendar (#553): what a new start and field clash with, and the write.

Runs are movable (user decision 2026-11-18, replacing D-RES-03-1). ``evaluate_run_move`` says
what a move would mean, like ``soccer.calendar_moves.evaluate`` does for a match:

* refused (red, never written): the field is not a rescue field the run's league may use;
* amber (confirmable, by kind): the field is busy then (another run, a match, a calendar item
  holding it), the team is busy (its match, run or calendar item), or a judge seated on the run
  is busy (another run's seat, a match they referee, a calendar item seat);
* played: a scored or signed run moves only with the red confirmation, as a played match.

``commit_run_move`` writes it under the tournament lock with the version check; the run's save
bumps ``version`` and auditlog records the change with the request's actor.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Q

from core.archive import lock_tournament
from core.concurrency import Stale
from core.models import Field
from rescue.calendar_feed import run_length
from rescue.models import RescueRun, RunPerson

LOCATION = "run_location_busy"
TEAM = "run_team_busy"
JUDGE = "run_judge_busy"
PLAYED = "played_run"
PLAYED_SENTENCE = (
    "This run has been played (scored or signed). Moving it changes when it was played."
)
PLAYED_STATUSES = (RescueRun.Status.SCORED, RescueRun.Status.SIGNED)


@dataclass
class RunVerdict:
    refused: list[str] = field(default_factory=list)
    soft: list[str] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)
    played: bool = False

    def asks(self, confirmed_kinds) -> bool:
        """Whether the user still has to confirm: an amber kind or the played one not confirmed."""
        wanted = set(self.kinds) | ({PLAYED} if self.played else set())
        return not wanted <= set(confirmed_kinds)

    @property
    def lines(self) -> list[str]:
        return ([PLAYED_SENTENCE] if self.played else []) + self.soft


def _hhmm(moment, tz) -> str:
    return f"{moment.astimezone(tz):%H:%M}"


def _other_runs(tournament, start, end, exclude):
    """Scheduled runs of ``tournament`` overlapping ``[start, end)`` (lengths as on the calendar)."""
    rows = (
        RescueRun.objects.filter(
            stage__league__tournament=tournament,
            start_time__isnull=False,
            start_time__lt=end,
            # No run is longer than a day: a cheap lower bound before the exact length check.
            start_time__gt=start - datetime.timedelta(days=1),
        )
        .exclude(status=RescueRun.Status.CANCELLED)
        .exclude(pk__in=list(exclude))
        .select_related("team", "field", "map")
    )
    return [r for r in rows if r.start_time + run_length(r) > start]


def _matches(tournament, start, end):
    from soccer.models import Match
    from soccer.scheduling import effective_match_duration

    rows = (
        Match.objects.filter(
            stage__league__tournament=tournament,
            scheduled_start__isnull=False,
            scheduled_start__lt=end,
            scheduled_start__gt=start - datetime.timedelta(days=1),
            is_bye=False,
        )
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
        )
        .prefetch_related("match_referees__referee")
    )
    return [m for m in rows if m.scheduled_start + effective_match_duration(m) > start]


def evaluate_run_move(run, start, location, *, moving=()) -> RunVerdict:
    """What moving ``run`` to ``start`` on ``location`` means. ``moving`` names the other runs
    moving in the same request (a shift), which are not counted as in the way."""
    from core.team_events import _blocking, events_overlapping, field_event_spans

    tournament = run.stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    verdict = RunVerdict(played=run.status in PLAYED_STATUSES)
    league = run.stage.league
    if location is None or not Field.usable_by(league).filter(pk=location.pk).exists():
        name = location.name if location is not None else "That location"
        verdict.refused.append(f"{name} is not a rescue field {league.abbrev} may use.")
        return verdict
    end = start + run_length(run)
    when = f"{_hhmm(start, tz)}-{_hhmm(end, tz)}"
    others = _other_runs(tournament, start, end, {run.pk, *moving})
    matches = _matches(tournament, start, end)

    def amber(kind, line):
        verdict.kinds.add(kind)
        verdict.soft.append(line)

    for other in others:
        if other.field_id == location.pk:
            team = other.team.name if other.team_id else "no team"
            amber(LOCATION, f"{location.name} already has run {other.pk} ({team}) at {when}.")
    for match in matches:
        if match.field_id == location.pk:
            amber(LOCATION, f"{location.name} already has {match.code} at {when}.")
    for _s, _e, name in field_event_spans(tournament, [location.pk], start=start, end=end).get(
        location.pk, []
    ):
        amber(LOCATION, f"{location.name} is held by the calendar item {name} at {when}.")

    if run.team_id:
        team = run.team
        for other in others:
            if other.team_id == team.pk:
                amber(TEAM, f"{team.name} already has run {other.pk} on {other.field.name}.")
        for match in matches:
            if team.pk in (match.home_team_id, match.away_team_id):
                amber(TEAM, f"{team.name} already plays {match.code} then.")
        for event in events_overlapping(tournament, [team.pk], start, end):
            amber(TEAM, f"{team.name} is in the calendar item {event.name} then.")

    seats = list(RunPerson.objects.filter(run=run).select_related("user"))
    if seats:
        users = {seat.user_id: seat.user for seat in seats}
        busy_runs = {r.pk for r in others}
        for seat in RunPerson.objects.filter(run_id__in=busy_runs, user_id__in=users):
            amber(JUDGE, f"{_name(users[seat.user_id])} is already on run {seat.run_id} then.")
        for match in matches:
            for row in match.match_referees.all():
                if row.referee.user_id in users:
                    amber(JUDGE, f"{_name(users[row.referee.user_id])} referees {match.code} then.")
        items = (
            _blocking(tournament, start, end)
            .filter(
                Q(teameventuser__user_id__in=users)
                | Q(teameventreferee__referee__user_id__in=users)
            )
            .values_list("name", "teameventuser__user_id", "teameventreferee__referee__user_id")
        )
        for name, seat_user, referee_user in items:
            user_id = seat_user if seat_user in users else referee_user
            if user_id in users:
                amber(JUDGE, f"{_name(users[user_id])} is in the calendar item {name} then.")
    verdict.soft = list(dict.fromkeys(verdict.soft))
    return verdict


def _name(user) -> str:
    return user.get_full_name() or user.email or str(user)


def commit_run_move(run, version: int, start, location) -> RescueRun:
    """Write the move under the tournament lock: ``Stale`` when the run changed since ``version``,
    ``TournamentArchived`` when the tournament was archived. ``start=None`` takes the run off the
    calendar (the run form allows a run with no start); it keeps its field."""
    with transaction.atomic():
        lock_tournament(run.stage.league.tournament_id)
        fresh = RescueRun.objects.select_for_update().get(pk=run.pk)
        if fresh.version != version:
            raise Stale(fresh)
        fresh.start_time = start
        fresh.field = location
        fresh.clean()
        fresh.save()
    return fresh
