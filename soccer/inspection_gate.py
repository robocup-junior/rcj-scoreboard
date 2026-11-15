"""Soccer's side of inspection: matches as occasions, and the gate on a match (#403).

``inspection.rules`` knows robots, days and occasion keys; here a soccer match becomes the
occasion ``match:<pk>``, and the clearances are asked per match and side. Used by the match page,
Enter results, the referee API and the inspection desk's per-match views.
"""

from __future__ import annotations

import datetime

from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone

from core.models import tournament_tz
from core.roles import Cap
from inspection.models import LeagueInspection
from inspection.rules import Need, Request, occasion_clearances
from inspection.service import (
    confirm_conditions_of,
    day_bounds,
    robots_per_team,
    tournament_today,
)
from inspection.sports import ExtraTab, Occasion
from soccer.models import Match

SPORT = "soccer"
_PREFIX = "match:"


def match_occasion(match) -> str:
    """The occasion key a full inspection before ``match`` is recorded under."""
    return f"{_PREFIX}{match.pk}"


def match_key(match) -> str | None:
    """``match_occasion`` of ``match``, or None without a match (a plain, daily inspection)."""
    return None if match is None else match_occasion(match)


def matches_by_occasion(keys) -> dict:
    """``{occasion key: Match}`` for the match occasions among ``keys`` (one query), each with
    its teams and tournament loaded."""
    by_pk = {pk: key for key in keys if (pk := match_pk(key)) is not None}
    if not by_pk:
        return {}
    matches = Match.objects.filter(pk__in=by_pk).select_related(
        "home_team", "away_team", "stage__league__tournament"
    )
    return {by_pk[match.pk]: match for match in matches}


def match_pk(key: str) -> int | None:
    """The match a ``match_occasion`` key names; None for any other key."""
    if not key.startswith(_PREFIX):
        return None
    try:
        return int(key[len(_PREFIX) :])
    except ValueError:
        return None


def match_date(match, today: datetime.date) -> datetime.date:
    """The match's local date, or ``today`` when it has no start time."""
    if match.scheduled_start is None:
        return today
    return match.scheduled_start.astimezone(tournament_tz(match.stage.league.tournament)).date()


def first_match_starts(team_ids, date, tz) -> dict:
    """``{team_id: earliest scheduled_start}`` on ``date`` in ``tz``, in one query.

    Byes and cancelled matches don't count; teams without a match that day are absent.
    """
    team_ids = list(team_ids)
    start, end = day_bounds(date, tz)
    matches = (
        Match.objects.filter(scheduled_start__gte=start, scheduled_start__lt=end, is_bye=False)
        .filter(Q(home_team_id__in=team_ids) | Q(away_team_id__in=team_ids))
        .exclude(status=Match.Status.CANCELLED)
        .order_by("scheduled_start")
        .values_list("home_team_id", "away_team_id", "scheduled_start")
    )
    starts = {}
    for home_id, away_id, scheduled_start in matches:
        starts.setdefault(home_id, scheduled_start)
        starts.setdefault(away_id, scheduled_start)
    return starts


def match_clearances(matches, *, today=None, profile=None) -> dict:
    """``{(match_id, side): TeamClearance}`` for the scheduled-with-teams matches.

    The date is the match's local date (today when unscheduled). Byes and sides whose team is
    not known yet (pairing pending) are skipped. Matches need ``stage__league__tournament``,
    ``home_team`` and ``away_team`` loaded. ``profile`` (unsaved is fine) replaces the saved
    setup of their league, for asking what another mode would require.
    """
    matches = [m for m in matches if not m.is_bye]
    if not matches:
        return {}
    league_ids = {m.stage.league_id for m in matches}
    if profile is not None:
        profiles = {league_id: profile for league_id in league_ids}
    else:
        profiles = {
            p.league_id: p for p in LeagueInspection.objects.filter(league_id__in=league_ids)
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
                Request(
                    (match.pk, side),
                    team,
                    profiles.get(match.stage.league_id),
                    date,
                    side,
                    match_occasion(match),
                    match.scheduled_start,
                    SPORT,
                )
            )
    return occasion_clearances(requests)


def match_blocks(matches, *, today=None) -> dict:
    """``{match_id: [TeamClearance, ...]}``: for each scheduled match the teams with a robot
    that may not play (``TeamClearance.blocked`` says whether the whole team cannot).

    Only scheduled matches are gated: a match that was played or forfeited is over, and a
    forfeit or withdrawal is never blocked.
    """
    scheduled = [m for m in matches if m.status == Match.Status.SCHEDULED]
    out = {}
    for (match_id, _side), clearance in match_clearances(scheduled, today=today).items():
        if clearance.cant_play:
            out.setdefault(match_id, []).append(clearance)
    return out


def match_block(match) -> list:
    """The ``TeamClearance``s of one match with robots that may not play (``[]``: all may)."""
    return match_blocks([match]).get(match.pk, [])


def confirm_conditions(match, condition_ids, *, user, via) -> int:
    """Mark the match's open conditions in ``condition_ids`` as met; the count newly confirmed.

    Only conditions of this match's two teams (their robots' open Conditionals) can be
    confirmed; other ids are ignored. An inspection whose conditions are now all met is
    cleared. The caller holds ``lock_tournament``, so a concurrent clear or inspection is seen.
    """
    return confirm_conditions_of(
        match_block(match), condition_ids, match_occasion(match), user=user, via=via
    )


def upcoming_matches(team) -> list:
    """The team's matches that can still be played, soonest first (byes and cancelled ones out)."""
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
    robot count (the model default when there is no setup yet).
    """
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
    profile = LeagueInspection.objects.filter(league=league).first()
    profile = profile or LeagueInspection(league=league)
    profile.mode = LeagueInspection.Mode.EVERY_GAME
    clearances = match_clearances(matches, today=today, profile=profile)
    count = 0
    for match in matches:
        for side in ("home", "away"):
            clearance = clearances.get((match.pk, side))
            if clearance and any(Need.PREGAME_INSPECTION in r.needs for r in clearance.robots):
                count += 1
                break
    return count


class SoccerHooks:
    """Soccer's occasions: the matches of a team (``match:<pk>``)."""

    has_before_each = True
    occasion_noun = "match"
    # The module registry is soccer's own page, shown as a tab of the inspection hub.
    extra_tabs = (
        ExtraTab("modules", "Modules", "soccer:inspection_modules", Cap.INSPECTION_RECORD),
    )
    # What the modules panel of a robot on the team page needs: the MAC field and its QR scanner.
    page_scripts = (
        "js/mac_input.js",
        "js/camera.js",
        "js/jsqr.min.js",
        "js/mac_scanner.js",
        "js/module_combobox.js",
    )

    @staticmethod
    def before_each_warning(league) -> str | None:
        count = pregame_matches_today(league)
        return pregame_warning_text(count) if count else None

    @staticmethod
    def surplus_robots_url(league) -> str:
        return reverse(
            "soccer:inspection_surplus_robots",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
        )

    @staticmethod
    def robot_extras(request, robot) -> str:
        """The robot's modules on the team page: attach, detach and (committee) register."""
        from django.template.loader import render_to_string

        from core.scopes import staff_snapshot
        from soccer.models import Module

        team = robot.team
        tournament = team.league.tournament
        caps = staff_snapshot(request.user, tournament).caps(team.league)
        return render_to_string(
            "soccer/inspection/_robot_modules.html",
            {
                "tournament": tournament,
                "league": team.league,
                "team": team,
                "robot": robot,
                "caps": caps,
                "can_write": not tournament.is_archived,
                "modules": robot.modules.order_by("mac_address"),
                "unassigned_modules": Module.objects.filter(
                    tournament=tournament, robot__isnull=True
                ).order_by("mac_address"),
            },
            request=request,
        )

    @staticmethod
    def scan(tournament, raw, staff) -> tuple[str | None, str]:
        """``(robot page URL, "")`` for a scanned module code, or ``(None, why not)``."""
        from inspection.nav import team_url
        from soccer.views.inspection import scanned_robot

        found = scanned_robot(tournament, raw)
        if isinstance(found, str):
            return None, found
        if Cap.INSPECTION_RECORD not in staff.caps(found.team.league):
            return None, "You do not inspect robots in that league."
        return team_url(tournament.slug, found.team, found.number), ""

    @staticmethod
    def _occasion(match) -> Occasion:
        start = match.scheduled_start
        label = f"match {match.label}"
        if start is not None:
            tz = tournament_tz(match.stage.league.tournament)
            label += f" at {start.astimezone(tz):%H:%M}"
        return Occasion(match_occasion(match), label, start)

    def next_occasion(self, team, now: datetime.datetime | None = None) -> Occasion | None:
        now = now or timezone.now()
        for match in upcoming_matches(team):
            if match.scheduled_start is not None and match.scheduled_start >= now:
                return self._occasion(match)
        return None

    def occasions_today(self, team, day: datetime.date) -> list[Occasion]:
        tz = tournament_tz(team.league.tournament)
        start, end = day_bounds(day, tz)
        matches = (
            Match.objects.filter(
                Q(home_team=team) | Q(away_team=team),
                scheduled_start__gte=start,
                scheduled_start__lt=end,
                is_bye=False,
            )
            .exclude(status=Match.Status.CANCELLED)
            .select_related("stage__league__tournament")
            .order_by("scheduled_start", "pk")
        )
        return [self._occasion(match) for match in matches]

    def occasion_label(self, key: str) -> str:
        pk = match_pk(key)
        match = Match.objects.filter(pk=pk).first() if pk is not None else None
        return f"match {match.label}" if match is not None else ""

    def occasion_error(self, robot, setup, key: str, *, correcting: bool = False) -> str | None:
        pk = match_pk(key)
        match = (
            Match.objects.select_related("stage").filter(pk=pk).first() if pk is not None else None
        )
        if match is None:
            return "That match does not exist."
        return pregame_match_error(robot, setup, match, correcting=correcting)

    def occasion_starts(self, keys) -> dict[str, datetime.datetime | None]:
        pks = {pk: key for key in keys if (pk := match_pk(key)) is not None}
        return {
            pks[pk]: start
            for pk, start in Match.objects.filter(pk__in=pks).values_list("pk", "scheduled_start")
        }
