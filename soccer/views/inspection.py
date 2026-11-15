"""Soccer's robot inspection pages: the surplus robots, the module registry and the module
actions of a robot. The robot's own page is the team page of the ``inspection`` app."""

import re
from functools import cached_property

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.archive_views import TournamentLockedPostMixin
from core.crud import FormPageMixin
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import League, Team
from core.nav import safe_next_url
from core.roles import Cap, Sport
from core.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    resolve_filters,
    sport_key,
)
from inspection.hub import tab_bar
from inspection.models import (
    Robot,
)
from inspection.nav import team_url
from inspection.service import (
    robots_per_team,
)
from soccer.models import Module
from soccer.module_forms import ModuleForm
from soccer.modules import MAC_PATTERN, normalize_mac

# The Modules tab's saved filter (one per sport, ``?sport=``) and its Assigned choices.
MODULES_LIST = "inspection_modules"
ASSIGNED = {"yes": "To a robot", "no": "Not assigned"}


def _form_error_text(form):
    return "; ".join(e for errors in form.errors.values() for e in errors)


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


def scanned_robot(tournament, raw):
    """The robot a module MAC (scanned or typed) belongs to, or the user-facing error string."""
    mac = normalize_mac(raw)
    if not re.fullmatch(MAC_PATTERN, mac):
        return "That is not a valid module MAC address."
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
    profile = getattr(robot.team.league, "inspection_setup", None)
    if profile is None:
        return f"Module {mac} belongs to a league without inspection."
    if robot.number > robots_per_team(profile):
        return f"Module {mac} belongs to a robot outside this league's inspection profile."
    return robot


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

    def filter_spec(self):
        return FilterSpec(
            key=sport_key(MODULES_LIST, self.sport),
            fields={"q": clean_text, "assigned": lambda raw: raw if raw in ASSIGNED else None},
            carry=("sport",),
        )

    @cached_property
    def sport(self):
        sport = self.request.GET.get("sport", "")
        return sport if sport in League.Type.values else ""

    @staticmethod
    def narrow(modules, values):
        """``modules`` that match the search (MAC, label, team, robot) and the Assigned choice."""
        if text := values.get("q"):
            match = (
                Q(mac_address__icontains=text)
                | Q(label__icontains=text)
                | Q(team__name__icontains=text)
                | Q(robot__team__name__icontains=text)
            )
            number = text.lstrip("#")
            if number.isdigit():
                match |= Q(robot__number=int(number))
            modules = modules.filter(match)
        if values.get("assigned") == "yes":
            modules = modules.filter(robot__isnull=False)
        elif values.get("assigned") == "no":
            modules = modules.filter(robot__isnull=True)
        return modules

    def get_context_data(self, **kwargs):
        everything = Module.objects.filter(tournament=self.tournament)
        spec = self.filter_spec()
        state = resolve_filters(self.request, self.tournament, spec)
        modules = self.narrow(everything, state.values).select_related("robot__team", "team")
        tabs = tab_bar(self.request, self.tournament, self.staff, self.sport, "modules")
        return super().get_context_data(
            modules=modules,
            tabs=tabs,
            assigned_choices=list(ASSIGNED.items()),
            **filter_bar_context(
                spec,
                state,
                shown=len(modules),
                total=everything.count(),
                noun="module",
                q_label="Search",
                choices=(("assigned", "Assigned", ASSIGNED),),
            ),
            **kwargs,
        )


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
