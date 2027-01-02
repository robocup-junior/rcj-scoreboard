"""Soccer's side of inspection: matches as occasions, and the gate on a match (#403).

``inspection.occasions`` holds what every sport shares; here a soccer match becomes the
occasion ``match:<pk>``, and the clearances are asked per match and side. Used by the match page,
Enter results, the referee API and the inspection desk's per-match views.
"""

from __future__ import annotations

from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from core.models import tournament_tz
from core.roles import Cap
from inspection.models import InspectionPoint, LeagueInspection, Robot
from inspection.occasions import OccasionKind
from inspection.rules import Need
from inspection.service import day_bounds, robots_per_team, tournament_today
from inspection.sports import SportDefaults
from soccer.models import Match


def pregame_match_error(robot, profile, match, *, correcting=False) -> str | None:
    """Why a full inspection cannot be recorded for ``match`` (None when it can).

    The league must be in every-game mode, the match unplayed, not cancelled and not a bye,
    and it must be one of the robot's team's matches with the robot fielded. Registering it
    ahead of a later match is allowed (a deliberate choice); it is never done by default.
    ``correcting``: the committee fixing a record that already exists, so a played match is fine.
    """
    if profile.mode != profile.Mode.EVERY_GAME:
        return _("This league does not inspect before every match.")
    # Checked before anything that names the match: the key may be another tournament's.
    if robot.team_id not in (match.home_team_id, match.away_team_id):
        return _("That is not a match of this team.")
    if match.is_bye or (not correcting and match.status != Match.Status.SCHEDULED):
        return _("Match %(code)s is not an upcoming match.") % {"code": match.code}
    if match.stage.league_id != robot.team.league_id or robot.number > robots_per_team(profile):
        return _("This robot does not play that match.")
    return None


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
    before_each = InspectionPoint(league=league, moment=InspectionPoint.Moment.BEFORE_EACH)
    clearances = KIND.clearances(matches, today=today, profile=profile, points=(before_each,))
    count = 0
    for match in matches:
        for side in ("home", "away"):
            clearance = clearances.get((match.pk, side))
            if clearance and any(Need.PREGAME_INSPECTION in r.needs for r in clearance.robots):
                count += 1
                break
    return count


class SoccerOccasions(OccasionKind):
    """Soccer's occasions: the matches of a team (``match:<pk>``)."""

    sport = "soccer"
    model = Match
    noun = "match"
    start_field = "scheduled_start"
    open_statuses = (Match.Status.SCHEDULED,)
    cancelled_status = Match.Status.CANCELLED
    order_tail = ("stage__order", "sequence", "pk")
    select = ("stage__league__tournament", "field")
    panel_id = "before-kickoff"
    panel_title = gettext_lazy("Before kick-off")
    other_link_label = ""
    # The soccer pages of the inspection section (the module registry is the Modules tool).
    view_prefixes = ("soccer:inspection_surplus_robots", "soccer:robot_")
    # What the modules panel of a robot on the team page needs: the MAC field and its QR scanner
    # (the page loads camera.js itself, for its photos).
    page_scripts = (
        "js/mac_input.js",
        "js/jsqr.min.js",
        "js/mac_scanner.js",
    )
    has_scan = True
    defaults = SportDefaults(2, "block")  # a soccer league: two robots, a missing one blocks

    team_fields = ("home_team", "away_team")

    def queryset(self):
        return Match.objects.filter(is_bye=False)

    def entries(self, match):
        """Both sides whose team is known; a bye, or a pairing still pending, asks nothing."""
        if match.is_bye:
            return
        for side in ("home", "away"):
            team = getattr(match, f"{side}_team") if getattr(match, f"{side}_team_id") else None
            if team is not None:
                yield (match.pk, side), team, side

    def label(self, match) -> str:
        return _("match %(match)s") % {"match": match.label}

    def heading(self, match) -> str:
        return _("match %(match)s (%(home)s vs %(away)s)") % {
            "match": match.label,
            "home": match.home_label,
            "away": match.away_label,
        }

    def code(self, match) -> str:
        return match.code

    def is_next(self, match, now) -> bool:
        return match.scheduled_start is not None and match.scheduled_start >= now

    def error(self, robot, setup, match, *, correcting=False) -> str | None:
        return pregame_match_error(robot, setup, match, correcting=correcting)

    def before_each_warning(self, league) -> str | None:
        count = pregame_matches_today(league)
        return self.warning_text(count) if count else None

    def surplus_robots_url(self, league) -> str:
        return reverse(
            "soccer:inspection_surplus_robots",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
        )

    def warning_text(self, count) -> str:
        return ngettext(
            "%(count)s match today needs a pre-game inspection.",
            "%(count)s matches today will need a pre-game inspection.",
            count,
        ) % {"count": count}

    def confirm_url(self, match) -> str:
        return reverse(
            "soccer:match_inspection_confirm",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )

    def can_confirm(self, caps) -> bool:
        return True  # the match page's referee confirms; the view has already let them in

    def clear_next(self, match) -> str:
        return reverse(
            "soccer:match_edit",
            kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
        )

    def block_pill(self, block):
        if block.blocked:
            return "danger", _("%(team)s cannot play") % {"team": block.team.name}
        if block.warns:
            return "warn", _("%(team)s not inspected") % {"team": block.team.name}
        return "", ""

    def block_intro(self, block) -> str:
        if block.blocked:
            return _(
                "Every robot of this team is missing its inspection or has open conditions, so "
                "the team cannot play until that is sorted out. A team that cannot meet them "
                "forfeits."
            )
        if not block.can_play:
            return _(
                "No robot of this team is cleared. This league only warns, so the team may still play."
            )
        if block.warns:
            return _(
                "The robots below are not cleared. This league only warns, so they may still play."
            )
        return _("Only the robots below must stay out of the match until that is sorted out.")

    def robot_line(self, block, robot):
        headline = (
            _("Robot %(number)s is not cleared")
            if block.on_missing == "warn"
            else _("Robot %(number)s may not play")
        )
        reasons = f"({robot.reasons_for(self.noun)})"
        return headline % {"number": robot.number}, reasons, "muted"

    def inspect_label(self, robot) -> str:
        return _("Inspect robot %(number)s now") % {"number": robot.number}

    def clear_prompt(self, robot) -> str:
        return _("Committee: why clear robot %(number)s?") % {"number": robot.number}

    def robot_extras(self, request, robot) -> str:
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
                # The "Assign existing module" pick list: MAC and label, searchable by both.
                "module_choices": [
                    (m.pk, f"{m.mac_address} · {m.label}" if m.label else m.mac_address)
                    for m in Module.objects.filter(
                        tournament=tournament, robot__isnull=True
                    ).order_by("mac_address")
                ],
            },
            request=request,
        )

    def scan(self, tournament, raw, staff) -> tuple[Robot | None, str]:
        """``(robot, "")`` for a module code (scanned or typed), or ``(None, why not)``."""
        from soccer.views.inspection import scanned_robot

        found = scanned_robot(tournament, raw)
        if isinstance(found, str):
            return None, found
        if Cap.INSPECTION_RECORD not in staff.caps(found.team.league):
            return None, _("You do not inspect robots in that league.")
        return found, ""


KIND = SoccerOccasions()
