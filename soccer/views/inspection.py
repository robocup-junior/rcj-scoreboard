"""Soccer's robot inspection pages: the surplus robots, the module registry and the module
actions of a robot. The robot's own page is the team page of the ``inspection`` app."""

import re
from functools import cached_property

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext, pgettext_lazy
from django.views.generic import TemplateView, View

from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentLockedPostMixin
from core.models import League, Team
from core.roles import Cap, Sport
from core.web.crud import FormPageMixin
from core.web.forms_rendering import form_error_text
from core.web.nav import safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    resolve_filters,
    sport_key,
)
from inspection.models import (
    Robot,
)
from inspection.nav import team_url
from inspection.service import (
    robots_per_team,
)
from inspection.team_views import scoped_robot
from soccer.forms import ModuleForm
from soccer.models import Module
from soccer.modules import MAC_PATTERN, MODULES_LIST, normalize_mac

# The Assigned choices of the registry's filter bar.
ASSIGNED = {"yes": gettext_lazy("To a robot"), "no": gettext_lazy("Not assigned")}


class InspectionSurplusRobotsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    """Robots above the profile's ``robots_per_team``: list them and delete the ticked ones."""

    template_name = "soccer/inspection/surplus_robots.html"
    required_caps = Cap.LEAGUE_CONFIGURE

    def surplus(self):
        profile = getattr(self.league, "inspection_setup", None)
        if profile is None:
            raise Http404("League is not inspectable.")  # not translated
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
            messages.success(
                request,
                ngettext(
                    "Deleted %(count)s surplus robot.", "Deleted %(count)s surplus robots.", deleted
                )
                % {"count": deleted},
            )
        else:
            messages.info(request, _("No robots were ticked."))
        return redirect(self.url("soccer:inspection_surplus_robots"))


def scanned_robot(tournament, raw):
    """The robot a module MAC (scanned or typed) belongs to, or the user-facing error string."""
    mac = normalize_mac(raw)
    if not re.fullmatch(MAC_PATTERN, mac):
        return _("That is not a valid module MAC address.")
    module = (
        Module.objects.select_related("robot__team__league__inspection_setup")
        .filter(tournament=tournament, mac_address__iexact=mac)
        .first()
    )
    if module is None:
        return _("No registered module with MAC %(mac)s.") % {"mac": mac}
    robot = module.robot
    if robot is None:
        return _("Module %(mac)s is registered but not assigned to a robot.") % {"mac": mac}
    profile = getattr(robot.team.league, "inspection_setup", None)
    if profile is None:
        return _("Module %(mac)s belongs to a league without inspection.") % {"mac": mac}
    if robot.number > robots_per_team(profile):
        return _("Module %(mac)s belongs to a robot outside this league's inspection profile.") % {
            "mac": mac
        }
    return robot


class _RobotScopedMixin(CapabilityRequiredMixin, LeagueScopedMixin):
    """Resolve the URL's robot within this league's profile; anything foreign 404s. Modules are
    soccer's: another sport's league 404s for whoever passes the capability gate."""

    required_caps = Cap.INSPECTION_RECORD

    def post(self, request, *args, **kwargs):
        if self.league.league_type != League.Type.SOCCER:
            raise Http404("Modules are for soccer leagues.")  # not translated
        return self.write(request, *args, **kwargs)

    @cached_property
    def profile(self):
        profile = getattr(self.league, "inspection_setup", None)
        if profile is None:
            raise Http404("League is not inspectable.")  # not translated
        return profile

    @cached_property
    def robot(self):
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        return scoped_robot(self.tournament, team, self.profile, self.kwargs["number"])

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

    def write(self, request, *args, **kwargs):
        form = ModuleForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            messages.error(
                request,
                _("Could not register module: %(reason)s") % {"reason": form_error_text(form)},
            )
            return self.redirect_to_robot()
        module = form.save(commit=False)
        module.tournament = self.tournament
        module.robot = self.robot
        if _save_module(module):
            messages.success(request, _("Module %(mac)s registered.") % {"mac": module.mac_address})
        else:
            messages.error(request, ModuleForm.DUPLICATE_MAC_ERROR)
        return self.redirect_to_robot()


class RobotModuleAttachView(_RobotScopedMixin, View):
    def write(self, request, *args, **kwargs):
        module_pk = parse_pk(request.POST.get("module_pk"))
        if module_pk is None:
            messages.error(request, _("Pick a module to assign."))
            return self.redirect_to_robot()
        module = get_object_or_404(
            Module, pk=module_pk, tournament=self.tournament, robot__isnull=True
        )
        module.robot = self.robot
        module.save()
        messages.success(request, _("Module %(mac)s assigned.") % {"mac": module.mac_address})
        return self.redirect_to_robot()


class RobotModuleDetachView(_RobotScopedMixin, View):
    def write(self, request, *args, **kwargs):
        module = get_object_or_404(Module, pk=self.kwargs["module_pk"], robot=self.robot)
        module.robot = None
        module.save()
        messages.success(request, _("Module %(mac)s detached.") % {"mac": module.mac_address})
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
        return self.url("soccer:modules")

    def success_message(self, module):
        return _("Module saved.")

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
            status=200 if data is None else form.invalid_status,
        )

    def get(self, request, *args, **kwargs):
        return self.render_form()

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return self.render_form(request.POST)


class ModuleRegistryView(_ModuleFormView):
    """The module registry, soccer's Modules tool: inspectors read it, the committee registers
    and edits."""

    template_name = "soccer/inspection/modules.html"
    required_caps = {"GET": Cap.INSPECTION_RECORD, "POST": Cap.SOCCER_MODULES_MANAGE}

    def filter_spec(self):
        return FilterSpec(
            key=sport_key(MODULES_LIST, Sport.SOCCER),
            fields={"q": clean_text, "assigned": lambda raw: raw if raw in ASSIGNED else None},
        )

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
        return super().get_context_data(
            modules=modules,
            assigned_choices=list(ASSIGNED.items()),
            **filter_bar_context(
                spec,
                state,
                shown=len(modules),
                total=everything.count(),
                noun="module",
                q_label=pgettext("search field", "Search"),
                choices=(("assigned", _("Assigned"), ASSIGNED),),
            ),
            **kwargs,
        )


class ModuleEditView(FormPageMixin, _ModuleFormView):
    """Edit a module's MAC / type / label; ``?next=`` (validated) returns to the opener."""

    template_name = "soccer/inspection/module_edit.html"
    submit_label = pgettext_lazy("button", "Save")

    @cached_property
    def module(self):
        return get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)

    def get_form_title(self):
        return _("Edit module %(mac)s") % {"mac": self.module.mac_address}

    def get_success_url(self):
        return safe_next_url(self.request) or self.url("soccer:modules")

    def success_message(self, module):
        return _("Module %(mac)s updated.") % {"mac": module.mac_address}

    def get_context_data(self, **kwargs):
        return super().get_context_data(next_url=safe_next_url(self.request), **kwargs)


class ModuleDeleteView(CapabilityRequiredMixin, View):
    required_caps = Cap.SOCCER_MODULES_MANAGE
    capability_sport = Sport.SOCCER

    def post(self, request, *args, **kwargs):
        get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament).delete()
        messages.success(request, _("Module deleted."))
        return redirect(self.url("soccer:modules"))
