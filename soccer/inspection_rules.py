"""One resolver for "may this robot play, and what is missing?" (#403).

Everything that shows or enforces inspection asks here: the dashboard, the team list, Enter
results, the match page and the referee API. The rules depend on the league profile's mode,
which the league's active inspection points decide (``LeagueInspectionProfile.mode``: the
strictest one wins, "before each match" over "every tournament day" over "once"):

- ``once``: the robot's latest inspection counts for the rest of the event.
- ``daily``: each match day needs its own inspection.
- ``every_game``: each robot needs a full inspection recorded for that match.

In every mode an open Conditional on the robot's latest inspection blocks it (it carries over
until cleared or replaced by a newer inspection), and a robot above ``robots_per_team`` is
ignored. A team can play when any fielded robot can; with no profile nothing is enforced.
Forfeits and withdrawals are never blocked: this only describes who may take the field.
"""

from __future__ import annotations

import dataclasses
import datetime
from dataclasses import dataclass
from enum import StrEnum

from core.models import tournament_tz
from soccer.inspection import day_bounds, robots_per_team, tournament_today


class Need(StrEnum):
    INSPECTION = "inspection"  # once: never inspected
    INSPECTION_TODAY = "inspection_today"  # daily: nothing on the match's date
    FAILED = "failed"  # the inspection that counts is Fail
    CONDITIONS = "conditions"  # the latest inspection is an open Conditional
    PREGAME_INSPECTION = "pregame_inspection"  # every game: none recorded for this match


NEED_TEXT = {
    Need.INSPECTION: "not inspected",
    Need.INSPECTION_TODAY: "not inspected today",
    Need.FAILED: "failed its inspection",
    Need.CONDITIONS: "has open conditions",
    Need.PREGAME_INSPECTION: "needs an inspection before this match",
}

# Worst first, for the team rollup.
STATUS_RANK = ("missing", "failed", "conditional", "pregame", "ok")


def worst_status(statuses) -> str:
    present = set(statuses)
    return next((status for status in STATUS_RANK if status in present), "ok")


@dataclass(frozen=True)
class RobotClearance:
    number: int
    robot_id: int | None
    name: str
    inspection: object | None  # the record that counts (latest on or before the date)
    open_conditions: tuple  # every condition of an open Conditional, met or not
    pregame_inspected: bool | None  # None outside every_game
    needs: tuple
    status: str  # "ok" | "conditional" | "failed" | "missing" | "pregame" (display)
    note: str = ""  # the notes of the inspection recorded on the date itself

    @property
    def can_play(self) -> bool:
        return not self.needs

    @property
    def reasons(self) -> str:
        return ", ".join(NEED_TEXT[need] for need in self.needs)


@dataclass(frozen=True)
class TeamClearance:
    team: object
    mode: str | None  # None: no profile, nothing is enforced
    date: datetime.date
    robots: tuple
    side: str = ""
    match: object | None = None

    @property
    def can_play(self) -> bool:
        return self.mode is None or any(robot.can_play for robot in self.robots)

    @property
    def blocked(self) -> bool:
        return not self.can_play

    @property
    def status(self) -> str:
        if self.mode is None:
            return "missing"
        return worst_status(robot.status for robot in self.robots) if self.robots else "missing"

    @property
    def cant_play(self) -> tuple:
        """The fielded robots that may not play (all of them when the team is blocked)."""
        return tuple(robot for robot in self.robots if not robot.can_play)

    @property
    def label(self) -> str:
        """The short marker on Enter results."""
        if not self.cant_play:
            return ""
        if not self.blocked:
            return f"Robot {self.cant_play[0].number} blocked"
        if any(Need.CONDITIONS in robot.needs for robot in self.cant_play):
            return "Blocked: confirm conditions"
        robots = ", ".join(f"robot {robot.number}" for robot in self.cant_play)
        return f"Inspection due: {robots}"

    @property
    def message(self) -> str:
        if not self.cant_play:
            return ""
        parts = "; ".join(f"robot {r.number} {r.reasons}" for r in self.cant_play)
        if self.blocked:
            return f"{self.team.name} cannot play: {parts}."
        return f"{self.team.name}: {parts}; it may not play."


def match_date(match, today: datetime.date) -> datetime.date:
    """The match's local date, or ``today`` when it has no start time."""
    if match.scheduled_start is None:
        return today
    return match.scheduled_start.astimezone(tournament_tz(match.stage.league.tournament)).date()


@dataclass(frozen=True)
class _Request:
    key: object
    team: object
    profile: object
    date: datetime.date
    side: str = ""
    match: object | None = None
    mode: str | None = None  # the profile's mode, read once per resolve


def _with_modes(requests) -> list:
    """``requests`` with each profile's mode filled in (read once per profile). A profile
    whose league has no active point inspects nothing: it counts as no profile."""
    modes = {}
    out = []
    for r in requests:
        if r.profile is None:
            out.append(r)
            continue
        key = id(r.profile)
        if key not in modes:
            modes[key] = r.profile.mode
        out.append(
            dataclasses.replace(r, mode=modes[key])
            if modes[key] is not None
            else dataclasses.replace(r, profile=None)
        )
    return out


def _resolve(requests) -> dict:
    """``{request.key: TeamClearance}`` for ``requests`` in a constant number of queries."""
    from soccer.models import Inspection, InspectionCondition, Match, Robot

    requests = _with_modes(list(requests))
    profiled = [r for r in requests if r.profile is not None]
    team_ids = {r.team.pk for r in profiled}
    robots = {}
    if team_ids:
        for robot in Robot.objects.filter(team_id__in=team_ids):
            robots.setdefault(robot.team_id, {})[robot.number] = robot
    by_robot = {}
    open_ids = []
    if team_ids:
        max_date = max(r.date for r in profiled)
        for inspection in (
            Inspection.objects.filter(robot__team_id__in=team_ids, inspection_date__lte=max_date)
            .select_related("checklist_version__checklist")
            .order_by("robot_id", "-inspection_date", "-pk")
        ):
            by_robot.setdefault(inspection.robot_id, []).append(inspection)
            if inspection.is_open_conditional:
                open_ids.append(inspection.pk)
    # When each game a record was made for starts (one query, only if there are such records).
    tied = {i.for_match_id for rows in by_robot.values() for i in rows if i.for_match_id}
    starts = (
        dict(Match.objects.filter(pk__in=tied).values_list("pk", "scheduled_start")) if tied else {}
    )
    for rows in by_robot.values():
        for i in rows:
            i.for_match_start = starts.get(i.for_match_id)
    conditions = {}
    if open_ids:
        for condition in (
            InspectionCondition.objects.filter(inspection_id__in=open_ids)
            .select_related("met_by", "met_match")
            .order_by("inspection_id", "position", "id")
        ):
            conditions.setdefault(condition.inspection_id, []).append(condition)
    match_ids = {r.match.pk for r in profiled if r.match is not None and r.mode == "every_game"}
    pregame = {}
    if match_ids:
        for inspection in Inspection.objects.filter(for_match_id__in=match_ids):
            pregame[(inspection.robot_id, inspection.for_match_id)] = inspection

    out = {}
    for req in requests:
        if req.profile is None:
            out[req.key] = TeamClearance(req.team, None, req.date, (), req.side, req.match)
            continue
        out[req.key] = TeamClearance(
            req.team,
            req.mode,
            req.date,
            tuple(
                _robot_clearance(
                    req, number, robots.get(req.team.pk, {}), by_robot, conditions, pregame
                )
                for number in range(1, robots_per_team(req.profile) + 1)
            ),
            req.side,
            req.match,
        )
    return out


def _counts_for(inspection, match) -> bool:
    """Whether ``inspection`` can carry over to ``match``.

    A record made for a game later than ``match`` (registered ahead of time) must not block
    an earlier game, even on the same day; one for this or an earlier game does.
    """
    if inspection.for_match_id is None or match is None or inspection.for_match_id == match.pk:
        return True
    start = inspection.for_match_start
    if start is None or match.scheduled_start is None:
        return False
    return start <= match.scheduled_start


def _robot_clearance(req, number, robots, by_robot, conditions, pregame) -> RobotClearance:
    from soccer.models import Inspection, LeagueInspectionProfile

    mode = req.mode
    Mode = LeagueInspectionProfile.Mode
    robot = robots.get(number)
    history = by_robot.get(robot.pk, []) if robot else []
    latest = next(
        (i for i in history if i.inspection_date <= req.date and _counts_for(i, req.match)),
        None,
    )
    needs = []
    open_conditions = ()
    pregame_inspected = None
    counted = latest

    if latest is not None and latest.is_open_conditional:
        needs.append(Need.CONDITIONS)
        open_conditions = tuple(conditions.get(latest.pk, ()))
    elif mode == Mode.EVERY_GAME:
        recorded = pregame.get((robot.pk, req.match.pk)) if robot and req.match else None
        pregame_inspected = recorded is not None
        counted = recorded
        if recorded is None:
            needs.append(Need.PREGAME_INSPECTION)
        elif recorded.result == Inspection.Result.FAIL:
            needs.append(Need.FAILED)
    elif latest is None:
        needs.append(Need.INSPECTION if mode == Mode.ONCE else Need.INSPECTION_TODAY)
    elif latest.result == Inspection.Result.FAIL:
        if mode == Mode.ONCE or latest.inspection_date == req.date:
            needs.append(Need.FAILED)
        else:
            needs.append(Need.INSPECTION_TODAY)
    elif mode == Mode.DAILY and latest.inspection_date < req.date:
        needs.append(Need.INSPECTION_TODAY)

    if Need.CONDITIONS in needs:
        status = "conditional"
    elif Need.FAILED in needs:
        status = "failed"
    elif Need.INSPECTION in needs or Need.INSPECTION_TODAY in needs:
        status = "missing"
    elif Need.PREGAME_INSPECTION in needs:
        status = "pregame"
    else:
        status = "ok"
    shown = counted if counted is not None else latest
    return RobotClearance(
        number=number,
        robot_id=robot.pk if robot else None,
        name=robot.name if robot else "",
        inspection=shown,
        open_conditions=open_conditions,
        pregame_inspected=pregame_inspected,
        needs=tuple(needs),
        status=status,
        note=(shown.notes or "") if shown and shown.inspection_date == req.date else "",
    )


def resolve_days(items) -> dict:
    """``{(team_id, date): TeamClearance}`` for ``(team_id, date, team, profile)`` items."""
    items = list(items)
    return _resolve(
        _Request((tid, date), team, profile, date) for tid, date, team, profile in items
    )


def day_clearances(teams, profile, date) -> dict:
    """``{team_id: TeamClearance}`` for ``teams`` of one league on ``date`` (no match).

    In every-game mode there is no match to look at: robots read "pregame" ("Inspection before
    each match") unless something else blocks them.
    """
    teams = list(teams)
    return _resolve(_Request(team.pk, team, profile, date) for team in teams)


def match_clearances(matches, *, today=None, profile=None) -> dict:
    """``{(match_id, side): TeamClearance}`` for the scheduled-with-teams matches.

    The date is the match's local date (today when unscheduled). Byes and sides whose team is
    not known yet (pairing pending) are skipped. Matches need ``stage__league__tournament``,
    ``home_team`` and ``away_team`` loaded. ``profile`` (unsaved is fine) replaces the saved
    profile of their league, for asking what another mode would require.
    """
    from soccer.models import LeagueInspectionProfile

    matches = [m for m in matches if not m.is_bye]
    if not matches:
        return {}
    league_ids = {m.stage.league_id for m in matches}
    if profile is not None:
        profiles = {league_id: profile for league_id in league_ids}
    else:
        profiles = {
            p.league_id: p for p in LeagueInspectionProfile.objects.filter(league_id__in=league_ids)
        }
    todays = {}
    requests = []
    for match in matches:
        tournament = match.stage.league.tournament
        if tournament.pk not in todays:
            todays[tournament.pk] = today or tournament_today(tournament)
        date = match_date(match, todays[tournament.pk])
        for side in ("home", "away"):
            team = getattr(match, f"{side}_team") if getattr(match, f"{side}_team_id") else None
            if team is None:
                continue
            requests.append(
                _Request(
                    (match.pk, side),
                    team,
                    profiles.get(match.stage.league_id),
                    date,
                    side,
                    match,
                )
            )
    return _resolve(requests)


def match_blocks(matches, *, today=None) -> dict:
    """``{match_id: [TeamClearance, ...]}``: for each scheduled match the teams with a robot
    that may not play (``TeamClearance.blocked`` says whether the whole team cannot).

    Only scheduled matches are gated: a match that was played or forfeited is over, and a
    forfeit or withdrawal is never blocked.
    """
    from soccer.models import Match

    scheduled = [m for m in matches if m.status == Match.Status.SCHEDULED]
    out = {}
    for (match_id, _side), clearance in match_clearances(scheduled, today=today).items():
        if clearance.cant_play:
            out.setdefault(match_id, []).append(clearance)
    return out


def match_block(match) -> list:
    """The ``TeamClearance``s of one match with robots that may not play (``[]``: all may)."""
    return match_blocks([match]).get(match.pk, [])


def block_message(blocks) -> str:
    return " ".join(block.message for block in blocks)


def upcoming_matches(team) -> list:
    """The team's matches that can still be played, soonest first (byes and cancelled ones out)."""
    from django.db.models import F, Q

    from soccer.models import Match

    return list(
        Match.objects.filter(
            Q(home_team=team) | Q(away_team=team), status=Match.Status.SCHEDULED, is_bye=False
        )
        .select_related("stage__league__tournament", "field")
        .order_by(F("scheduled_start").asc(nulls_last=True), "stage__order", "sequence", "pk")
    )


def pregame_match_error(robot, profile, match, *, correcting=False) -> str | None:
    """Why a full inspection cannot be recorded for ``match`` (None when it can).

    The league must be in every-game mode, the match unplayed, not cancelled and not a bye,
    and it must be one of the robot's team's matches with the robot fielded. Registering it
    ahead of a later match is allowed (a deliberate choice); it is never done by default.
    ``correcting``: the committee fixing a record that already exists, so a played match is fine.
    """
    from soccer.models import Match

    if profile.mode != profile.Mode.EVERY_GAME:
        return "This league does not inspect before every match."
    if match.is_bye or (not correcting and match.status != Match.Status.SCHEDULED):
        return f"Match {match.code} is not an upcoming match."
    if robot.team_id not in (match.home_team_id, match.away_team_id):
        return f"Match {match.code} is not a match of this team."
    if match.stage.league_id != robot.team.league_id or robot.number > robots_per_team(profile):
        return "This robot does not play that match."
    return None


def pregame_warning_text(count: int) -> str:
    noun = "match" if count == 1 else "matches"
    verb = "needs" if count == 1 else "will need"
    return f"{count} {noun} today {verb} a pre-game inspection."


def pregame_matches_today(league, *, today=None) -> int:
    """How many matches of ``league`` on its local day need a pre-game inspection (#403).

    Scheduled matches with a team on each side, where the resolver still asks for a pre-game
    inspection of at least one fielded robot: what switching the league to every-game mode
    puts in front of the inspection desk. Read as every-game whatever is saved, with the saved
    robot count (the model default when there is no profile yet).
    """
    from soccer.models import LeagueInspectionProfile, Match

    tournament = league.tournament
    today = today or tournament_today(tournament)
    start, end = day_bounds(today, tournament_tz(tournament))
    matches = list(
        Match.objects.filter(
            stage__league=league,
            status=Match.Status.SCHEDULED,
            scheduled_start__gte=start,
            scheduled_start__lt=end,
            home_team__isnull=False,
            away_team__isnull=False,
        )
        .exclude(is_bye=True)
        .select_related("stage__league__tournament", "home_team", "away_team")
    )
    profile = LeagueInspectionProfile.objects.filter(league=league).first()
    profile = profile or LeagueInspectionProfile(league=league)
    profile.mode = LeagueInspectionProfile.Mode.EVERY_GAME
    clearances = match_clearances(matches, today=today, profile=profile)
    count = 0
    for match in matches:
        for side in ("home", "away"):
            clearance = clearances.get((match.pk, side))
            if clearance and any(Need.PREGAME_INSPECTION in r.needs for r in clearance.robots):
                count += 1
                break
    return count
