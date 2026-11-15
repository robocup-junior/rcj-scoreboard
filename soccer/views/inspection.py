"""Soccer's robot inspection pages: the league dashboard, the module registry and the module
actions of a robot. The robot's own page is the team page of the ``inspection`` app."""

import datetime
import re
from functools import cached_property

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.archive_views import TournamentLockedPostMixin
from core.crud import FormPageMixin
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import League, Team, tournament_tz
from core.nav import safe_next_url
from core.roles import Cap, Sport
from inspection.hub import tab_bar
from inspection.models import (
    Robot,
)
from inspection.nav import team_url
from inspection.service import (
    day_bounds,
    league_inspection_robots,
    mint_robots,
    robots_per_team,
    rollup_status,
    tournament_today,
)
from soccer.inspection_gate import (
    first_match_starts,
)
from soccer.models import Module
from soccer.module_forms import ModuleForm
from soccer.modules import MAC_PATTERN, normalize_mac


def _requested_date(request, today):
    try:
        return datetime.date.fromisoformat(request.GET.get("date") or "")
    except ValueError:
        return today


def _form_error_text(form):
    return "; ".join(e for errors in form.errors.values() for e in errors)


class _NextMatches:
    """The dashboard's every-game "Next match" column."""

    def _next_matches(self, teams, view_date, tz) -> dict:
        """``{team_id: {"match", "clearance"}}``: each team's first unreported game that day."""

        from soccer.inspection_gate import match_clearances
        from soccer.models import Match

        start, end = day_bounds(view_date, tz)
        ids = [team.pk for team in teams]
        matches = list(
            Match.objects.filter(
                scheduled_start__gte=start,
                scheduled_start__lt=end,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            .filter(Q(home_team_id__in=ids) | Q(away_team_id__in=ids))
            .select_related("home_team", "away_team", "stage__league__tournament")
            .order_by("scheduled_start", "pk")
        )
        clearances = match_clearances(matches)
        found = {}
        for match in matches:
            for side in ("home", "away"):
                team_id = getattr(match, f"{side}_team_id")
                if team_id in ids and team_id not in found and (match.pk, side) in clearances:
                    found[team_id] = {"match": match, "clearance": clearances[(match.pk, side)]}
        return found


class LeagueInspectionDashboardView(
    _NextMatches, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    template_name = "soccer/inspection/dashboard.html"
    required_caps = Cap.INSPECTION_RECORD

    def get_context_data(self, **kwargs):
        tz = tournament_tz(self.tournament)
        today = tournament_today(self.tournament)
        view_date = _requested_date(self.request, today)
        is_today = view_date == today
        teams = list(self.league.teams.order_by("name"))
        starts = first_match_starts((team.pk for team in teams), view_date, tz)
        profile = getattr(self.league, "inspection_setup", None)
        archived = self.tournament.is_archived
        if profile is not None and not archived:  # an archived tournament is read-only
            mint_robots(teams, profile)
        robots = league_inspection_robots(teams, profile, view_date)
        if archived:  # the robot page 404s for a number without a row, so don't link to it
            existing = _existing_robot_numbers(teams)
            robots = {
                pk: [row for row in rows if (pk, row["robot"]) in existing]
                for pk, rows in robots.items()
            }
        names = {
            (team_id, number): name
            for team_id, number, name in Robot.objects.filter(team__in=teams)
            .exclude(name="")
            .values_list("team_id", "number", "name")
        }
        for team_id, team_robots in robots.items():
            for row in team_robots:
                row["name"] = names.get((team_id, row["robot"]), "")
        every_game = profile is not None and profile.mode == profile.Mode.EVERY_GAME
        next_matches = self._next_matches(teams, view_date, tz) if every_game else {}
        only_cant_play = every_game and self.request.GET.get("cant_play") == "1"
        now = timezone.now()
        rows = []
        for team in teams:
            first_match = starts.get(team.pk)
            row = {
                "team": team,
                "robots": robots[team.pk],
                "status": rollup_status(robots[team.pk]),
                "first_match": first_match,
                "started": is_today and first_match is not None and first_match <= now,
                "next_match": next_matches.get(team.pk),
            }
            if only_cant_play and not (
                row["next_match"] and row["next_match"]["clearance"].blocked
            ):
                continue
            rows.append(row)
        # Soonest first so teams about to play stand out; teams without a match that day last.
        rows.sort(key=lambda row: (row["first_match"] is None, row["first_match"] or now))
        return super().get_context_data(
            view_date=view_date,
            is_today=is_today,
            is_past=view_date < today,
            is_future=view_date > today,
            rows=rows,
            display_tz=tz,
            has_profile=profile is not None,
            mode_label=profile.get_mode_display() if profile is not None else "",
            every_game=every_game,
            only_cant_play=only_cant_play,
            cant_play_count=sum(1 for n in next_matches.values() if n["clearance"].blocked),
            **kwargs,
        )


class InspectionSurplusRobotsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    """Robots above the profile's ``robots_per_team``: list them and delete the ticked ones."""

    template_name = "soccer/inspection/surplus_robots.html"
    required_caps = Cap.LEAGUE_CONFIGURE

    def surplus(self):
        profile = getattr(self.league, "inspection_setup", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return Robot.objects.filter(
            team__league=self.league, number__gt=robots_per_team(profile)
        ).select_related("team")

    def get_context_data(self, **kwargs):
        robots = list(
            self.surplus()
            .annotate(
                inspection_count=Count("inspections", distinct=True),
                photo_count=Count("photos", distinct=True),
            )
            .order_by("team__name", "number")
        )
        return super().get_context_data(
            robots=robots, profile=self.league.inspection_setup, **kwargs
        )

    def locked_post(self, request, *args, **kwargs):
        ids = [pk for pk in request.POST.getlist("robot") if re.fullmatch("[0-9]+", pk)]
        deleted = 0
        for robot in self.surplus().filter(pk__in=ids):
            robot.delete()  # per row: the cascade is logged
            deleted += 1
        if deleted:
            noun = "robot" if deleted == 1 else "robots"
            messages.success(request, f"Deleted {deleted} surplus {noun}.")
        else:
            messages.info(request, "No robots were ticked.")
        return redirect(self.url("soccer:inspection_surplus_robots"))


def scanned_robot(tournament, raw, league=None):
    """The robot a scanned module MAC belongs to, or the user-facing error string. With a
    ``league`` the robot must be of it; without, any league of the tournament will do."""
    mac = normalize_mac(raw)
    if not re.fullmatch(MAC_PATTERN, mac):
        return "Scanned QR code is not a valid module MAC address."
    if league is not None and getattr(league, "inspection_setup", None) is None:
        return "League is not inspectable."
    module = (
        Module.objects.select_related("robot__team__league__inspection_setup")
        .filter(tournament=tournament, mac_address__iexact=mac)
        .first()
    )
    if module is None:
        return f"No registered module with MAC {mac}."
    robot = module.robot
    if robot is None:
        return f"Module {mac} is registered but not assigned to a robot."
    if league is not None and robot.team.league_id != league.id:
        return (
            f"Module {mac} belongs to {robot.team.league.abbrev}/{robot.team.name}, "
            "not this league."
        )
    profile = getattr(robot.team.league, "inspection_setup", None)
    if profile is None:
        return f"Module {mac} belongs to a league without inspection."
    if robot.number > robots_per_team(profile):
        return f"Module {mac} belongs to a robot outside this league's inspection profile."
    return robot


class InspectionScanRobotView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Resolve a scanned module MAC to the league's robot page, or bounce to the dashboard."""

    required_caps = Cap.INSPECTION_RECORD

    def get(self, request, *args, **kwargs):
        found = scanned_robot(self.tournament, request.GET.get("mac_address", ""), self.league)
        if isinstance(found, str):
            messages.error(request, found)
            return redirect(self.url("soccer:inspection_dashboard"))
        return redirect(team_url(self.tournament.slug, found.team, found.number))


def _existing_robot_numbers(teams) -> set:
    """``{(team_id, number)}`` of the Robot rows that exist for ``teams``."""
    return set(Robot.objects.filter(team__in=teams).values_list("team_id", "number"))


class _RobotScopedMixin(CapabilityRequiredMixin, LeagueScopedMixin):
    """Resolve the URL's robot within this league's profile; anything foreign 404s."""

    required_caps = Cap.INSPECTION_RECORD

    @cached_property
    def profile(self):
        profile = getattr(self.league, "inspection_setup", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    @cached_property
    def robot(self):
        # Mint only numbers the profile fields: a stray row would count as uninspected forever.
        number = self.kwargs["number"]
        if not 1 <= number <= robots_per_team(self.profile):
            raise Http404("No such robot in this league's inspection profile.")
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        if self.tournament.is_archived:  # read-only: a GET must not insert rows either
            return get_object_or_404(Robot, team=team, number=number)
        robot, _ = Robot.objects.get_or_create(team=team, number=number)
        return robot

    def redirect_to_robot(self):
        """Back to the robot's team page."""
        team = Team(pk=self.kwargs["team_pk"])  # only its pk is read: the URL is not looked up
        return redirect(team_url(self.tournament.slug, team, self.kwargs["number"]))


def _save_module(module) -> bool:
    """Save, absorbing the duplicate-MAC race the form check cannot catch; False on loss."""
    try:
        with transaction.atomic():
            module.save()
    except IntegrityError:
        return False
    return True


class RobotModuleRegisterView(_RobotScopedMixin, View):
    """Register a new module straight onto the robot: the committee's job, not the desk's."""

    required_caps = Cap.SOCCER_MODULES_MANAGE

    def post(self, request, *args, **kwargs):
        form = ModuleForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            messages.error(request, f"Could not register module: {_form_error_text(form)}")
            return self.redirect_to_robot()
        module = form.save(commit=False)
        module.tournament = self.tournament
        module.robot = self.robot
        if _save_module(module):
            messages.success(request, f"Module {module.mac_address} registered.")
        else:
            messages.error(request, ModuleForm.DUPLICATE_MAC_ERROR)
        return self.redirect_to_robot()


class RobotModuleAttachView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        module = get_object_or_404(
            Module, pk=request.POST.get("module_pk"), tournament=self.tournament, robot__isnull=True
        )
        module.robot = self.robot
        module.save()
        messages.success(request, f"Module {module.mac_address} assigned.")
        return self.redirect_to_robot()


class RobotModuleDetachView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        module = get_object_or_404(Module, pk=self.kwargs["module_pk"], robot=self.robot)
        module.robot = None
        module.save()
        messages.success(request, f"Module {module.mac_address} detached.")
        return self.redirect_to_robot()


class _ModuleFormView(CapabilityRequiredMixin, View):
    """GET renders ``ModuleForm`` for ``module``; POST saves it, surfacing a duplicate MAC.

    Modules are registered by the soccer committee; inspectors only assign them to robots.
    """

    template_name = None
    required_caps = Cap.SOCCER_MODULES_MANAGE
    capability_sport = Sport.SOCCER
    module = None

    def get_success_url(self):
        return self.url("soccer:inspection_modules")

    def success_message(self, module):
        return "Module saved."

    def render_form(self, data=None):
        form = ModuleForm(data=data, instance=self.module, tournament=self.tournament)
        if data is not None and form.is_valid():
            module = form.save(commit=False)
            module.tournament = self.tournament
            if _save_module(module):
                messages.success(self.request, self.success_message(module))
                return redirect(self.get_success_url())
            form.add_error("mac_address", ModuleForm.DUPLICATE_MAC_ERROR)
        return render(
            self.request,
            self.template_name,
            self.get_context_data(form=form),
            status=200 if data is None else 400,
        )

    def get(self, request, *args, **kwargs):
        return self.render_form()

    def post(self, request, *args, **kwargs):
        return self.render_form(request.POST)


class ModuleRegistryView(_ModuleFormView):
    """The registry, the Modules tab of the inspection hub: inspectors read it, the committee
    registers and edits."""

    template_name = "soccer/inspection/modules.html"
    required_caps = {"GET": Cap.INSPECTION_RECORD, "POST": Cap.SOCCER_MODULES_MANAGE}

    def get_context_data(self, **kwargs):
        modules = Module.objects.filter(tournament=self.tournament).select_related(
            "robot__team", "team"
        )
        sport = self.request.GET.get("sport", "")
        tabs = tab_bar(
            self.request,
            self.tournament,
            self.staff,
            sport if sport in League.Type.values else "",
            "modules",
        )
        return super().get_context_data(modules=modules, tabs=tabs, **kwargs)


class ModuleEditView(FormPageMixin, _ModuleFormView):
    """Edit a module's MAC / type / label; ``?next=`` (validated) returns to the opener."""

    template_name = "soccer/inspection/module_edit.html"
    submit_label = "Save"

    @cached_property
    def module(self):
        return get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)

    def get_form_title(self):
        return f"Edit module {self.module.mac_address}"

    def get_success_url(self):
        return safe_next_url(self.request) or self.url("soccer:inspection_modules")

    def success_message(self, module):
        return f"Module {module.mac_address} updated."

    def get_context_data(self, **kwargs):
        return super().get_context_data(next_url=safe_next_url(self.request), **kwargs)


class ModuleDeleteView(CapabilityRequiredMixin, View):
    required_caps = Cap.SOCCER_MODULES_MANAGE
    capability_sport = Sport.SOCCER

    def post(self, request, *args, **kwargs):
        get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament).delete()
        messages.success(request, "Module deleted.")
        return redirect(self.url("soccer:inspection_modules"))
