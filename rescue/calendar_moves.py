"""Moving a Rescue run on the calendar (#553): what a new start and field clash with, the write,
and the ``"run"`` mover the calendar's move, unplace and shift endpoints dispatch to
(``core.calendar_feed.register_mover``).

Runs are movable (user decision 2026-11-18, replacing D-RES-03-1). ``evaluate_run_move`` says
what a move would mean, like ``soccer.calendar_moves.evaluate`` does for a match:

* refused (red, never written): the field is not a rescue field the run's league may use, or
  the run is cancelled;
* amber (confirmable, by kind): the field is busy then (another run, a match, a calendar item
  holding it), the team is busy (its match, run or calendar item), or a judge seated on the run
  is busy (another run's seat, a match they referee, a calendar item seat);
* played: a running, scored or signed run moves only with the red confirmation, as a played
  match.

Lengths are ``run_length`` (the round's slot), the same the calendar card shows.
``commit_run_move`` writes under the tournament lock with the version check; the run's save
bumps ``version`` and auditlog records the change with the request's actor.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import zoneinfo
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404

from core.archive import TournamentArchived, lock_tournament
from core.calendar_feed import Mover, register_mover
from core.concurrency import Stale, check_token
from core.mixins import archived_response
from core.models import Field
from core.roles import Cap
from core.team_events import events_overlapping, field_event_spans, seats_overlapping
from core.views.calendar_api import BadRequest, ask_confirm, json_reply, read_confirm, refuse
from rescue.calendar_feed import run_length
from rescue.models import RescueRun, RunPerson

LOCATION = "run_location_busy"
TEAM = "run_team_busy"
JUDGE = "run_judge_busy"
PLAYED = "played_run"
PLAYED_SENTENCE = (
    "This run is being played or has been played (running, scored or signed). Moving it "
    "changes when it was played."
)
PLAYED_STATUSES = (RescueRun.Status.RUNNING, RescueRun.Status.SCORED, RescueRun.Status.SIGNED)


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
    """Scheduled runs of ``tournament`` overlapping ``[start, end)``."""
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
        .select_related("team", "field", "map", "round")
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
    tournament = run.stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    verdict = RunVerdict(played=run.status in PLAYED_STATUSES)
    league = run.stage.league
    if run.status == RescueRun.Status.CANCELLED:
        verdict.refused.append("A cancelled run is not on the calendar.")
        return verdict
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

    users = {
        seat.user_id: seat.user for seat in RunPerson.objects.filter(run=run).select_related("user")
    }
    if users:
        busy_runs = {r.pk for r in others}
        for seat in RunPerson.objects.filter(run_id__in=busy_runs, user_id__in=users):
            amber(JUDGE, f"{_name(users[seat.user_id])} is already on run {seat.run_id} then.")
        for match in matches:
            for row in match.match_referees.all():
                if row.referee.user_id in users:
                    amber(JUDGE, f"{_name(users[row.referee.user_id])} referees {match.code} then.")
        for name, user_id in seats_overlapping(tournament, users, start, end):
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


# --- The "run" mover: the calendar endpoints' writes for runs ------------------------------


def _run(api, raw) -> RescueRun:
    if not str(raw).isdigit():
        raise BadRequest("Name a run.")
    run = (
        RescueRun.objects.filter(pk=int(raw), stage__league__tournament=api.tournament)
        .select_related("stage__league__tournament", "team", "field", "map", "round")
        .first()
    )
    if run is None:
        raise Http404
    return run


def _may_move(api, run) -> bool:
    return Cap.SCHEDULE_EDIT in api.staff.caps(run.stage.league)


def _write(request, run, version, start, location, confirm):
    """Evaluate and write one run's move (or, ``start=None``, its unplace): refused 400, asked
    409 (amber kinds; a played run red), else saved."""
    if start is None:
        verdict = RunVerdict(played=run.status in PLAYED_STATUSES)
        if run.status == RescueRun.Status.CANCELLED:
            verdict.refused.append("A cancelled run is not on the calendar.")
    else:
        verdict = evaluate_run_move(run, start, location)
    if verdict.refused:
        return refuse(verdict.refused)
    if verdict.asks(confirm["kinds"]):
        played = verdict.played and PLAYED not in confirm["kinds"]
        return ask_confirm(
            [f"Run {run.pk}: {line}" for line in verdict.lines],
            strong=played,
            kinds=verdict.kinds | confirm["kinds"] | ({PLAYED} if verdict.played else set()),
        )
    try:
        commit_run_move(run, version, start, location)
    except TournamentArchived as exc:
        return archived_response(request, exc.tournament)
    except ValidationError as exc:
        return refuse(exc.messages)
    if start is None:
        return json_reply({"ok": True, "message": f"Run {run.pk} is unscheduled."})
    return json_reply({"ok": True, "message": f"Moved run {run.pk}."})


def move(api, request, body):
    """One run to a field (``table``) and ``start``."""
    run = _run(api, body.get("id"))
    if not _may_move(api, run):
        return json_reply({"error": "You may not move this run."}, 403)
    start = api.local_time(body.get("start"))
    raw = str(body.get("table", ""))
    location = (
        Field.objects.filter(pk=int(raw), tournament=api.tournament).first()
        if raw.isdigit()
        else None
    )
    version = body.get("version")
    if location is None or type(version) is not int:
        raise BadRequest("Name a field and the run's version.")
    check_token(run, version)
    return _write(request, run, version, start, location, read_confirm(body))


def unplace(api, request, body):
    """A run loses its start, as its form allows, and keeps its field; a played run asks the
    red confirmation first."""
    run = _run(api, body.get("id"))
    if not _may_move(api, run):
        return json_reply({"error": "You may not move this run."}, 403)
    version = body.get("version")
    if type(version) is not int:
        raise BadRequest("Name the run's version.")
    check_token(run, version)
    return _write(request, run, version, None, run.field, read_confirm(body))


def shift(api, request, body, minutes):
    """The selected runs (``runs``), each by ``minutes`` on its own field: ``preview`` answers
    per run for the drag, the first real call asks (amber clashes; a played run red), the call
    confirmed with the ``token`` of what was shown writes them all or none."""
    rows = body.get("runs")
    if not isinstance(rows, list) or not rows:
        raise BadRequest("Select one or more runs.")
    runs, versions = [], {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("version")) is not int:
            raise BadRequest("Send each run with its version.")
        run = _run(api, row.get("id"))
        if run.pk in versions:
            raise BadRequest("Each run only once.")
        if not _may_move(api, run):
            return json_reply({"error": f"You may not move run {run.pk}."}, 403)
        if run.start_time is None:
            raise BadRequest(f"Run {run.pk} has no start to shift.")
        versions[run.pk] = row["version"]
        runs.append(run)
    # Every changed run is named at once (``run:<id>`` tokens), nothing is written.
    api.check_items({"tokens": {f"run:{pk}": v for pk, v in versions.items()}}, run=runs)
    delta = datetime.timedelta(minutes=minutes)
    verdicts = {
        run.pk: evaluate_run_move(run, run.start_time + delta, run.field, moving=versions)
        for run in runs
    }
    refused = [f"Run {pk}: {line}" for pk, v in verdicts.items() for line in v.refused]
    if refused:
        return refuse(refused)
    if body.get("preview"):
        levels = {
            str(pk): "red" if v.played else "amber" if v.soft else "ok"
            for pk, v in verdicts.items()
        }
        return json_reply({"ok": True, "levels": levels})
    warnings = [f"Run {pk}: {line}" for pk, v in verdicts.items() for line in v.lines]
    strong = any(v.played for v in verdicts.values())
    token = hashlib.sha256(
        json.dumps([minutes, sorted(versions.items()), warnings]).encode()
    ).hexdigest()
    raw = body.get("confirm")
    raw = raw if isinstance(raw, dict) else {}
    if not raw.get("shift") or raw.get("token") != token or (strong and not raw.get("strong")):
        tz = zoneinfo.ZoneInfo(api.tournament.timezone)
        first = min(runs, key=lambda r: r.start_time)
        old, new = first.start_time.astimezone(tz), (first.start_time + delta).astimezone(tz)
        count = len(runs)
        head = f"Move {count} run{'s' if count != 1 else ''}: {old:%a %H:%M} → " + (
            f"{new:%a %H:%M}" if old.date() != new.date() else f"{new:%H:%M}"
        )
        if warnings:
            head += f" · {len(warnings)} warning{'s' if len(warnings) != 1 else ''}"
        return json_reply(
            {
                "needs_confirm": True,
                "shift": True,
                "strong": strong,
                "head": head,
                "warnings": warnings,
                "published": 0,
                "token": token,
            },
            409,
        )
    try:
        with transaction.atomic():
            for run in runs:
                commit_run_move(run, versions[run.pk], run.start_time + delta, run.field)
    except TournamentArchived as exc:
        return archived_response(request, exc.tournament)
    except ValidationError as exc:
        return refuse(exc.messages)
    count = len(runs)
    return json_reply(
        {
            "ok": True,
            "message": f"Moved {count} run{'s' if count != 1 else ''} by {minutes} minutes.",
        }
    )


register_mover("run", Mover(move=move, unplace=unplace, shift=shift))
