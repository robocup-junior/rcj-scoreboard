"""Moving a Rescue run on the calendar (#553): what a new start and field clash with, the write,
and the ``"run"`` mover the calendar's move, unplace and shift endpoints dispatch to
(``core.calendar.feed.register_mover``).

Runs are movable (user decision 2026-11-18, replacing D-RES-03-1). ``evaluate_run_move`` says
what a move would mean, like ``soccer.calendar.moves.evaluate`` does for a match:

* refused (red, never written): the field is not a rescue field the run's league may use;
* amber (confirmable, by kind): the run falls outside the tournament's dates or the field's
  hours for its league, the field is a test field the run is not already on, the field is busy
  then (another run, a match, a calendar item holding it), the team is busy (its match, run or
  calendar item), or a judge seated on the run is busy (another run's seat, a match they
  referee, a calendar item seat);
* played: a running, scored, signed or no-show run moves only with the red confirmation, as a played
  match.

Lengths are ``RescueRun.length`` (the round's slot), the same the calendar card shows.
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
from core.calendar.api_replies import BadRequest, ask_confirm, json_reply, read_confirm, refuse
from core.calendar.busy import holds
from core.calendar.feed import Mover, register_mover
from core.calendar.hours import TournamentHours, tournament_days
from core.concurrency import Stale, check_token
from core.mixins import archived_response
from core.models import Field
from core.people import service as people
from core.roles import Cap
from core.team_events.service import events_overlapping, field_event_spans, seats_overlapping
from core.team_events.writes import band_warnings
from rescue.models import RescueRun, RunPerson

LOCATION = "run_location_busy"
TEAM = "run_team_busy"
JUDGE = "run_judge_busy"
AVOID_PERIOD = "run_in_avoid_period"
OUTSIDE_DATES = "run_outside_tournament_dates"
OUTSIDE_HOURS = "run_outside_hours"
TEST_FIELD = "run_test_field"
PLAYED = "played_run"
PLAYED_SENTENCE = (
    "This run is being played or has been played (running, scored, signed or a no show). "
    "Moving it changes when it was played."
)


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
        .exclude(pk__in=list(exclude))
        .select_related("team", "field", "map", "round")
    )
    return [r for r in rows if r.start_time + r.length > start]


def _matches(tournament, start, end):
    from soccer.models import Match
    from soccer.schedule.timing import effective_match_duration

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


def tournament_span(days, tz):
    """``(first moment, moment after the last)`` of the tournament's ``days``, aware in ``tz``: the
    bound the generator and the move check share."""
    return (
        datetime.datetime.combine(days[0], datetime.time(), tzinfo=tz),
        datetime.datetime.combine(
            days[-1] + datetime.timedelta(days=1), datetime.time(), tzinfo=tz
        ),
    )


#: A run of a field without hours is "in the night" before or after these local hours.
NIGHT_FROM, NIGHT_TO = datetime.time(22), datetime.time(6)


def is_night(start, end, tz) -> bool:
    """Whether a run from ``start`` to ``end`` is not inside one day's 06:00-22:00."""
    start, end = start.astimezone(tz), end.astimezone(tz)
    return start.date() != end.date() or start.time() < NIGHT_TO or end.time() > NIGHT_FROM


def open_windows(hours, field, league, days, tz):
    """The sorted aware ``(start, end)`` windows ``field`` is open for ``league`` on ``days``, or
    ``None`` when it is not limited: a field nobody gave hours to (no painted day, no league or
    tournament hours) is left alone, as auto-place does. The one rule of the schedule generator
    (``rescue.schedule_fit``) and the run move check, which must agree."""
    if not any(hours.decided(field, day) or hours.windows(field, day) for day in days):
        return None
    return sorted(
        (
            datetime.datetime.combine(day, a, tzinfo=tz),
            datetime.datetime.combine(day, b, tzinfo=tz),
        )
        for day in days
        for a, b in hours.placement(field, league, day)
    )


def _place_checks(run, start, end, location, tz, when, amber):
    """The checks a match move makes on its table (``soccer.schedule.changes``
    ``placement_problems``): the tournament's days, the location's hours for the run's league,
    and a test field the run is not already on. Each asks through ``amber``."""
    tournament = run.stage.league.tournament
    league = run.stage.league
    days = tournament_days(tournament)
    first, last = tournament_span(days, tz)
    if start < first or end > last:
        amber(
            OUTSIDE_DATES,
            f"The run at {when} on {start.astimezone(tz):%a %d %b} would not fit inside the "
            f"tournament's dates ({days[0]:%a %d %b}-{days[-1]:%a %d %b}).",
        )
    hours = TournamentHours(tournament, [location])
    windows = open_windows(hours, location, league, days, tz)
    if windows is None:
        # No hours set: nothing limits the run, but one in the night is most likely a plan that
        # ran past the end of the day, so it asks (the generator does not clip it).
        if is_night(start, end, tz):
            amber(
                OUTSIDE_HOURS,
                f"{location.name} has no opening hours set and {when} is in the night: set "
                f"its hours on Fields & rooms, or move the run.",
            )
    elif not any(ws <= start and end <= we for ws, we in windows):
        amber(OUTSIDE_HOURS, f"{location.name} is not open for {league.abbrev} at {when}.")
    if location.is_test and location.pk != run.field_id:
        amber(
            TEST_FIELD,
            f"{location.name} is a test field: the schedule generator never puts runs there.",
        )


def evaluate_run_move(run, start, location, *, moving=(), judges=None, resized=False) -> RunVerdict:
    """What moving ``run`` to ``start`` on ``location`` means. ``moving`` names the other runs
    moving in the same request (a shift), which are not counted as in the way. ``judges``
    (``{user id: user}``) are the judges the run will have when the run page changes them;
    by default the ones seated on it. ``resized``: the run page gives the run a new length (a
    new map), so it may end somewhere new even where it starts as before."""
    tournament = run.stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    verdict = RunVerdict(played=run.status in RescueRun.PLAYED_STATUSES)
    league = run.stage.league
    if location is None or not Field.usable_by(league).filter(pk=location.pk).exists():
        name = location.name if location is not None else "That location"
        verdict.refused.append(f"{name} is not a rescue field {league.abbrev} may use.")
        return verdict
    end = start + run.length
    when = f"{_hhmm(start, tz)}-{_hhmm(end, tz)}"
    others = _other_runs(tournament, start, end, {run.pk, *moving})
    matches = _matches(tournament, start, end)

    def amber(kind, line):
        verdict.kinds.add(kind)
        verdict.soft.append(line)

    # Like the match page: a save that leaves the run's slot as it is (a new judge) is not asked
    # about its dates, hours or test field again.
    if resized or start != run.start_time or location.pk != run.field_id:
        _place_checks(run, start, end, location, tz, when, amber)

    users = (
        judges
        if judges is not None
        else {
            seat.user_id: seat.user
            for seat in RunPerson.objects.filter(run=run).select_related("user")
        }
    )
    held = holds(
        tournament,
        start,
        end,
        location_ids=[location.pk],
        user_ids=users,
        exclude_runs={run.pk, *moving},
    )
    for hold in held:
        if hold.location_id == location.pk:
            amber(LOCATION, f"{location.name} already has {hold.label} at {when}.")
    for _s, _e, name in field_event_spans(tournament, [location.pk], start=start, end=end).get(
        location.pk, []
    ):
        amber(LOCATION, f"{location.name} is held by the calendar item {name} at {when}.")
    # Avoid and Try to avoid periods of the run's league ask first, as they do for a match.
    span = {"key": run.pk, "starts_at": start, "ends_at": end}
    for warning in band_warnings(tournament, [span], lambda _item: {league.pk})[run.pk]:
        amber(AVOID_PERIOD, f"{warning.text} at {when}.")

    if run.team_id:
        team = run.team
        for other in others:
            if other.team_id == team.pk:
                amber(TEAM, f"{team.name} already has run {other.reference} on {other.field.name}.")
        for match in matches:
            if team.pk in (match.home_team_id, match.away_team_id):
                amber(TEAM, f"{team.name} already plays {match.code} then.")
        for event in events_overlapping(tournament, [team.pk], start, end):
            amber(TEAM, f"{team.name} is in the calendar item {event.name} then.")

    for line in judge_lines(tournament, users, start, end, held):
        amber(JUDGE, line)
    verdict.soft = list(dict.fromkeys(verdict.soft))
    return verdict


def judge_lines(tournament, users, start, end, held) -> list[str]:
    """What keeps the judges ``users`` (``{user id: user}``) busy during ``[start, end)``: the
    runs and matches among ``held`` (``core.calendar.busy.holds`` of that span) they are on, and
    the calendar items seating them. The run move check and bulk judge assignment share it."""
    lines = []
    for hold in held:
        for user_id in sorted(hold.user_ids & set(users)):
            name = _name(users[user_id])
            if hold.kind == "run":
                lines.append(f"{name} is already on {hold.label} then.")
            else:
                lines.append(f"{name} referees {hold.label} then.")
    for name, user_id in seats_overlapping(tournament, users, start, end):
        lines.append(f"{_name(users[user_id])} is in the calendar item {name} then.")
    return lines


def _name(user) -> str:
    return user.get_full_name() or user.email or str(user)


#: ``commit_run_move``'s default for the map and the judge: leave them as they are.
KEEP = object()


def commit_run_move(
    run, version: int, start, location, *, rescue_map=KEEP, judge=KEEP
) -> RescueRun:
    """Write the move under the tournament lock: ``Stale`` when the run changed since ``version``,
    ``TournamentArchived`` when the tournament was archived. ``start=None`` takes the run off the
    calendar; it keeps its field. The run page also sets the ``rescue_map`` and the ``judge`` (a
    user id, or ``None`` for nobody), in the same write."""
    with transaction.atomic():
        lock_tournament(run.stage.league.tournament_id)
        fresh = RescueRun.objects.select_for_update().get(pk=run.pk)
        if fresh.version != version:
            raise Stale(fresh)
        fresh.start_time = start
        fresh.field = location
        if rescue_map is not KEEP:
            fresh.map = rescue_map
        fresh.clean()
        fresh.save()
        if judge is not KEEP:
            for seat in RunPerson.objects.filter(run=fresh, role=people.JUDGE):
                if seat.user_id == judge:
                    judge = None
                else:
                    seat.delete()
            if judge is not None:
                RunPerson.objects.create(run=fresh, user_id=judge, role=people.JUDGE)
    return fresh


def check_run_change(run, start, location, confirmed_kinds, *, judges=None, resized=False):
    """The calendar's and the run page's one check of a new start (``None``: off the calendar),
    field and judges: ``(verdict, ask)``, ``ask`` the confirmation still missing
    (``{"lines", "strong", "kinds"}``) or ``None``. Refused when ``verdict.refused``."""
    if start is None:
        verdict = RunVerdict(played=run.status in RescueRun.PLAYED_STATUSES)
        if location.pk != run.field_id and not (
            Field.usable_by(run.stage.league).filter(pk=location.pk).exists()
        ):
            league = run.stage.league.abbrev
            verdict.refused.append(f"{location.name} is not a rescue field {league} may use.")
    else:
        verdict = evaluate_run_move(run, start, location, judges=judges, resized=resized)
    if verdict.refused or not verdict.asks(confirmed_kinds):
        return verdict, None
    return verdict, {
        "lines": verdict.lines,
        "strong": verdict.played and PLAYED not in confirmed_kinds,
        "kinds": verdict.kinds | set(confirmed_kinds) | ({PLAYED} if verdict.played else set()),
    }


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
    verdict, ask = check_run_change(run, start, location, confirm["kinds"])
    if verdict.refused:
        return refuse(verdict.refused)
    if ask:
        return ask_confirm(
            [f"Run {run.reference}: {line}" for line in ask["lines"]],
            strong=ask["strong"],
            kinds=ask["kinds"],
        )
    try:
        commit_run_move(run, version, start, location)
    except TournamentArchived as exc:
        return archived_response(request, exc.tournament)
    except ValidationError as exc:
        return refuse(exc.messages)
    if start is None:
        return json_reply({"ok": True, "message": f"Run {run.reference} is unscheduled."})
    return json_reply({"ok": True, "message": f"Moved run {run.reference}."})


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
            return json_reply({"error": "You may not move this run."}, 403)
        if run.start_time is None:
            raise BadRequest(f"Run {run.reference} has no start to shift.")
        versions[run.pk] = row["version"]
        runs.append(run)
    # Every changed run is named at once (``run:<id>`` tokens), nothing is written.
    api.check_items({"tokens": {f"run:{pk}": v for pk, v in versions.items()}}, run=runs)
    delta = datetime.timedelta(minutes=minutes)
    verdicts = {
        run.pk: evaluate_run_move(run, run.start_time + delta, run.field, moving=versions)
        for run in runs
    }
    refused = [f"Run {run.reference}: {line}" for run in runs for line in verdicts[run.pk].refused]
    if refused:
        return refuse(refused)
    if body.get("preview"):
        levels = {
            str(pk): "red" if v.played else "amber" if v.soft else "ok"
            for pk, v in verdicts.items()
        }
        return json_reply({"ok": True, "levels": levels})
    warnings = [f"Run {run.reference}: {line}" for run in runs for line in verdicts[run.pk].lines]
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
