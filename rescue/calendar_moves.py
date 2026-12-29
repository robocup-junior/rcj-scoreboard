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
from django.utils.formats import date_format
from django.utils.translation import gettext, ngettext, pgettext
from django.utils.translation import gettext_lazy as _

from core.archive import TournamentArchived, lock_tournament
from core.calendar.api_replies import BadRequest, ask_confirm, json_reply, read_confirm, refuse
from core.calendar.busy import Hold, holds
from core.calendar.feed import Mover, register_mover
from core.calendar.hours import TournamentHours, day_label, move_text, tournament_days
from core.concurrency import check_token
from core.mixins import archived_response
from core.models import Field, Stage
from core.people import seats as people
from core.roles import Cap
from core.team_events.service import BlockingEvents, field_event_spans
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
PLAYED_SENTENCE = _(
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
        return ([str(PLAYED_SENTENCE)] if self.played else []) + self.soft


def _hhmm(moment, tz) -> str:
    return f"{moment.astimezone(tz):%H:%M}"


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


def _place_checks(move, league, hours, tz, when, amber):
    """The checks a match move makes on its table (``soccer.schedule.changes``
    ``placement_problems``): the tournament's days, the location's hours for the run's league,
    and a test field the run is not already on. Each asks through ``amber``."""
    start, end, location = move.start, move.end, move.location
    days = tournament_days(league.tournament)
    first, last = tournament_span(days, tz)
    if start < first or end > last:
        amber(
            OUTSIDE_DATES,
            gettext(
                "The run at %(when)s on %(day)s would not fit inside the "
                "tournament's dates (%(first)s-%(last)s)."
            )
            % {
                "when": when,
                "day": day_label(start.astimezone(tz)),
                "first": day_label(days[0]),
                "last": day_label(days[-1]),
            },
        )
    windows = open_windows(hours, location, league, days, tz)
    if windows is None:
        # No hours set: nothing limits the run, but one in the night is most likely a plan that
        # ran past the end of the day, so it asks (the generator does not clip it).
        if is_night(start, end, tz):
            amber(
                OUTSIDE_HOURS,
                gettext(
                    "%(field)s has no opening hours set and %(when)s is in the night: set "
                    "its hours on Fields & rooms, or move the run."
                )
                % {"field": location.name, "when": when},
            )
    elif not any(ws <= start and end <= we for ws, we in windows):
        amber(
            OUTSIDE_HOURS,
            gettext("%(field)s is not open for %(league)s at %(when)s.")
            % {"field": location.name, "league": league.abbrev, "when": when},
        )
    if location.is_test and location.pk != move.run.field_id:
        amber(
            TEST_FIELD,
            gettext("%(field)s is a test field: the schedule generator never puts runs there.")
            % {"field": location.name},
        )


def _not_usable(name, league) -> str:
    return gettext("%(field)s is not a rescue field %(league)s may use.") % {
        "field": name,
        "league": league.abbrev,
    }


@dataclass
class RunMove:
    """``run`` on ``location`` from ``start`` to ``end``, to be checked. ``judges`` (``{user id:
    user}``) are the ones it will have. ``resized``: the run has a new length (or is a new run),
    so it may end somewhere new even where it starts as before. ``label``: only for a run that is
    not saved yet, what it is called; the other moves of the batch then clash with it."""

    run: RescueRun
    start: datetime.datetime
    end: datetime.datetime
    location: Field | None
    judges: dict
    resized: bool = False
    label: str = ""

    def hold(self) -> Hold:
        """What the proposed run takes, as ``core.calendar.busy.holds`` tells of a saved one."""
        return Hold(
            kind="run",
            pk=None,
            start=self.start,
            end=self.end,
            label=self.label,
            location_id=self.location.pk,
            team_ids=frozenset([self.run.team_id] if self.run.team_id else ()),
            user_ids=frozenset(self.judges),
            referee_ids=frozenset(),
            short=self.label,
            place=self.location.name,
            stage_id=self.run.stage_id,
        )


def evaluate_run_move(run, start, location, *, moving=(), judges=None, resized=False) -> RunVerdict:
    """What moving ``run`` to ``start`` on ``location`` means. ``moving`` names the other runs
    moving in the same request (a shift), which are not counted as in the way. ``judges``
    (``{user id: user}``) are the judges the run will have when the run page changes them;
    by default the ones seated on it. ``resized``: the run page gives the run a new length (a
    new map)."""
    if judges is None:
        seats = RunPerson.objects.filter(run=run).select_related("user")
        judges = {seat.user_id: seat.user for seat in seats}
    move = RunMove(run, start, start + run.length, location, judges, resized)
    (verdict,) = evaluate_run_moves(run.stage.league, [move], exclude_runs={run.pk, *moving})
    return verdict


def evaluate_run_moves(league, moves: list[RunMove], *, exclude_runs=()) -> list[RunVerdict]:
    """What each of ``moves``, runs of ``league``, means. Everything is read once for all of them,
    so a whole plan costs the queries of one run. ``exclude_runs``: pks of saved runs that are not
    in the way of any of them."""
    tournament = league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    usable = set(
        Field.usable_by(league)
        .filter(pk__in={move.location.pk for move in moves if move.location})
        .values_list("pk", flat=True)
    )
    verdicts = [RunVerdict(played=m.run.status in RescueRun.PLAYED_STATUSES) for m in moves]
    allowed = []
    for move, verdict in zip(moves, verdicts, strict=True):
        if move.location is not None and move.location.pk in usable:
            allowed.append((move, verdict))
        else:
            name = move.location.name if move.location is not None else gettext("That location")
            verdict.refused.append(_not_usable(name, league))
    if not allowed:
        return verdicts

    lo, hi = min(move.start for move, _ in allowed), max(move.end for move, _ in allowed)
    locations = {move.location.pk: move.location for move, _ in allowed}
    # The locations, the teams and the judges (core.calendar.busy, the check every move shares),
    # and the proposed runs themselves, a refused one included.
    held = holds(
        tournament,
        lo,
        hi,
        location_ids=locations,
        team_ids={move.run.team_id for move, _ in allowed if move.run.team_id},
        user_ids={user_id for move, _ in allowed for user_id in move.judges},
        exclude_runs=exclude_runs,
    )
    proposed = {id(move): move.hold() for move in moves if move.label and move.location}
    if proposed:
        held = _in_calendar_order(tournament, held, list(proposed.values()))
    item_spans = field_event_spans(tournament, locations, start=lo, end=hi)
    # Avoid and Try to avoid periods of the runs' league ask first, as they do for a match.
    periods = band_warnings(
        tournament,
        [{"key": id(m), "starts_at": m.start, "ends_at": m.end} for m, _ in allowed],
        lambda _item: {league.pk},
    )
    events = BlockingEvents(tournament, lo, hi)
    # Like the match page: a save that leaves the run's slot as it is (a new judge) is not asked
    # about its dates, hours or test field again.
    placed = [
        move
        for move, _ in allowed
        if move.resized
        or move.start != move.run.start_time
        or move.location.pk != move.run.field_id
    ]
    hours = (
        TournamentHours(tournament, list({m.location.pk: m.location for m in placed}.values()))
        if placed
        else None
    )
    for move, verdict in allowed:
        own = proposed.get(id(move))
        _evaluate(
            move,
            verdict,
            league,
            tz,
            hours=hours if move in placed else None,
            held=[h for h in held if h is not own and h.clashes(move.start, move.end)],
            items=[
                name
                for start, end, name in item_spans.get(move.location.pk, ())
                if start < move.end and move.start < end
            ],
            periods=periods[id(move)],
            events=events,
        )
    return verdicts


def _in_calendar_order(tournament, held, proposed: list[Hold]) -> list[Hold]:
    """``held`` with the ``proposed`` runs where ``holds`` lists them once they are saved: by
    stage, start and pk, a new run after the ones there."""
    rank = {
        pk: i
        for i, pk in enumerate(
            Stage.objects.filter(league__tournament=tournament).values_list("pk", flat=True)
        )
    }
    matches = [hold for hold in held if hold.kind == "match"]
    runs = [hold for hold in held if hold.kind == "run"] + proposed
    return matches + sorted(runs, key=lambda hold: (rank[hold.stage_id], hold.start))


def _evaluate(move, verdict, league, tz, *, hours, held, items, periods, events) -> None:
    """Fill ``verdict`` of one move with what is in its way: ``held`` and ``items`` (the names of
    calendar items on its location) during it, the ``periods`` it is inside, and the ``events`` of
    its team and judges. ``hours`` is ``None`` when the run stays where it is."""
    start, end, location = move.start, move.end, move.location
    when = f"{_hhmm(start, tz)}-{_hhmm(end, tz)} {end.astimezone(tz):%Z}"

    def amber(kind, line):
        verdict.kinds.add(kind)
        verdict.soft.append(line)

    if hours is not None:
        _place_checks(move, league, hours, tz, when, amber)
    for hold in held:
        if hold.location_id == location.pk:
            amber(
                LOCATION,
                gettext("%(field)s already has %(item)s at %(when)s.")
                % {"field": location.name, "item": hold.label, "when": when},
            )
    for name in items:
        amber(
            LOCATION,
            gettext("%(field)s is held by the calendar item %(item)s at %(when)s.")
            % {"field": location.name, "item": name, "when": when},
        )
    for warning in periods:
        amber(
            AVOID_PERIOD,
            gettext("%(warning)s at %(when)s.") % {"warning": warning.text, "when": when},
        )

    if move.run.team_id:
        team = move.run.team
        busy = [hold for hold in held if team.pk in hold.team_ids]
        for hold in busy:
            if hold.kind == "run":
                amber(
                    TEAM,
                    gettext("%(team)s already has %(run)s on %(field)s.")
                    % {"team": team.name, "run": hold.short, "field": hold.place},
                )
        for hold in busy:
            if hold.kind == "match":
                amber(
                    TEAM,
                    gettext("%(team)s already plays %(match)s then.")
                    % {"team": team.name, "match": hold.label},
                )
        for event in events.of_teams([team.pk], start, end):
            amber(TEAM, _in_item(team.name, event.name))

    for line in judge_lines(events, move.judges, start, end, held):
        amber(JUDGE, line)
    verdict.soft = list(dict.fromkeys(verdict.soft))


def _in_item(name, item) -> str:
    return gettext("%(name)s is in the calendar item %(item)s then.") % {
        "name": name,
        "item": item,
    }


def judge_lines(events, users, start, end, held) -> list[str]:
    """What keeps the judges ``users`` (``{user id: user}``) busy during ``[start, end)``: the
    runs and matches among ``held`` (``core.calendar.busy.holds`` of that span) they are on, and
    the calendar items seating them among ``events`` (``BlockingEvents``). The run move check and
    bulk judge assignment share it."""
    lines = []
    for hold in held:
        for user_id in sorted(hold.user_ids & set(users)):
            name = _name(users[user_id])
            if hold.kind == "run":
                lines.append(
                    gettext("%(name)s is already on %(run)s then.")
                    % {"name": name, "run": hold.label}
                )
            else:
                lines.append(
                    gettext("%(name)s referees %(match)s then.")
                    % {"name": name, "match": hold.label}
                )
    for name, user_id in events.seating(users, start, end):
        lines.append(_in_item(_name(users[user_id]), name))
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
        check_token(fresh, version)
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
            verdict.refused.append(_not_usable(location.name, run.stage.league))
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
        raise BadRequest(gettext("Name a run."))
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


def _run_line(run, line) -> str:
    return gettext("Run %(number)s: %(text)s") % {"number": run.reference, "text": line}


def _write(request, run, version, start, location, confirm):
    """Evaluate and write one run's move (or, ``start=None``, its unplace): refused 400, asked
    409 (amber kinds; a played run red), else saved."""
    verdict, ask = check_run_change(run, start, location, confirm["kinds"])
    if verdict.refused:
        return refuse(verdict.refused)
    if ask:
        return ask_confirm(
            [_run_line(run, line) for line in ask["lines"]],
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
        message = gettext("Run %(number)s is unscheduled.")
    else:
        message = gettext("Moved run %(number)s.")
    return json_reply({"ok": True, "message": message % {"number": run.reference}})


def move(api, request, body):
    """One run to a field (``table``) and ``start``."""
    run = _run(api, body.get("id"))
    if not _may_move(api, run):
        return json_reply({"error": gettext("You may not move this run.")}, 403)
    start = api.local_time(body.get("start"))
    raw = str(body.get("table", ""))
    location = (
        Field.objects.filter(pk=int(raw), tournament=api.tournament).first()
        if raw.isdigit()
        else None
    )
    version = body.get("version")
    if location is None or type(version) is not int:
        raise BadRequest(gettext("Name a field and the run's version."))
    check_token(run, version)
    return _write(request, run, version, start, location, read_confirm(body))


def unplace(api, request, body):
    """A run loses its start, as its form allows, and keeps its field; a played run asks the
    red confirmation first."""
    run = _run(api, body.get("id"))
    if not _may_move(api, run):
        return json_reply({"error": gettext("You may not move this run.")}, 403)
    version = body.get("version")
    if type(version) is not int:
        raise BadRequest(gettext("Name the run's version."))
    check_token(run, version)
    return _write(request, run, version, None, run.field, read_confirm(body))


def shift(api, request, body, minutes):
    """The selected runs (``runs``), each by ``minutes`` on its own field: ``preview`` answers
    per run for the drag, the first real call asks (amber clashes; a played run red), the call
    confirmed with the ``token`` of what was shown writes them all or none."""
    rows = body.get("runs")
    if not isinstance(rows, list) or not rows:
        raise BadRequest(gettext("Select one or more runs."))
    runs, versions = [], {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("version")) is not int:
            raise BadRequest(gettext("Send each run with its version."))
        run = _run(api, row.get("id"))
        if run.pk in versions:
            raise BadRequest(gettext("Each run only once."))
        if not _may_move(api, run):
            return json_reply({"error": gettext("You may not move this run.")}, 403)
        if run.start_time is None:
            raise BadRequest(
                gettext("Run %(number)s has no start to shift.") % {"number": run.reference}
            )
        versions[run.pk] = row["version"]
        runs.append(run)
    # Every changed run is named at once (``run:<id>`` tokens), nothing is written.
    api.check_items({"tokens": {f"run:{pk}": v for pk, v in versions.items()}}, run=runs)
    delta = datetime.timedelta(minutes=minutes)
    verdicts = {
        run.pk: evaluate_run_move(run, run.start_time + delta, run.field, moving=versions)
        for run in runs
    }
    refused = [_run_line(run, line) for run in runs for line in verdicts[run.pk].refused]
    if refused:
        return refuse(refused)
    if body.get("preview"):
        levels = {
            str(pk): "red" if v.played else "amber" if v.soft else "ok"
            for pk, v in verdicts.items()
        }
        return json_reply({"ok": True, "levels": levels})
    warnings = [_run_line(run, line) for run in runs for line in verdicts[run.pk].lines]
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
        head = ngettext("Move %(count)s run: %(move)s", "Move %(count)s runs: %(move)s", count) % {
            "count": count,
            "move": move_text(old, new),
        }
        if warnings:
            head += " · " + ngettext("%(count)s warning", "%(count)s warnings", len(warnings)) % {
                "count": len(warnings)
            }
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
            "message": ngettext(
                "Moved %(count)s run by %(minutes)s minutes.",
                "Moved %(count)s runs by %(minutes)s minutes.",
                count,
            )
            % {"count": count, "minutes": minutes},
        }
    )


register_mover("run", Mover(move=move, unplace=unplace, shift=shift))


def calendar_fit(stage, teams, fields):
    """``fit(start, length, pairs)`` for ``stage``: the earliest start at or after ``start``
    where every ``(team name, field name)`` of ``pairs`` is free for ``length``."""
    from core.calendar.hours import TournamentHours, tournament_days
    from core.team_events.models import AVOID
    from core.team_events.plan import _busy
    from core.team_events.planner import align_up
    from core.team_events.service import labelled_events

    league = stage.league
    tournament = league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    days = tournament_days(tournament)
    end_of_days = tournament_span(days, tz)[1]
    team_by_name = {t.name: t for t in teams}
    field_by_name = {f.name: f for f in fields}
    team_busy, field_busy = _busy(
        tournament, [t.pk for t in team_by_name.values()], [f.pk for f in field_by_name.values()]
    )
    avoid = [
        (event.starts_at, event.ends_at)
        for event, league_id in labelled_events(tournament, AVOID)
        if league_id in (None, league.pk)
    ]
    hours = TournamentHours(tournament, list(field_by_name.values()))
    open_by_field = {}
    for f in field_by_name.values():
        windows = open_windows(hours, f, league, days, tz)
        if windows is not None:
            open_by_field[f.pk] = windows

    def blocked_until(start, end, pairs):
        for span_start, span_end in avoid:
            if span_start < end and start < span_end:
                return span_end
        for team_name, field_name in pairs:
            team, field = team_by_name[team_name], field_by_name[field_name]
            for span_start, span_end in team_busy.get(team.pk, []) + field_busy.get(field.pk, []):
                if span_start < end and start < span_end:
                    return span_end
            if field.pk in open_by_field:
                windows = open_by_field[field.pk]
                if not any(ws <= start and end <= we for ws, we in windows):
                    return min((ws for ws, _ in windows if ws > start), default=end_of_days)
        return None

    def fit(start, length, pairs):
        candidate = start
        while candidate < end_of_days:
            later = blocked_until(candidate, candidate + length, pairs)
            if later is None:
                return candidate
            candidate = align_up(later, 5)
        raise ValueError(
            gettext(
                "The runs do not fit before the end of the tournament: "
                "no free time for %(count)s run(s) of %(minutes)s minutes from %(start)s."
            )
            % {
                "count": len(pairs),
                "minutes": int(length.total_seconds() // 60),
                "start": date_format(start.astimezone(tz), pgettext("date format", "D j M H:i T")),
            }
        )

    return fit
