"""Robot inspection: league profile, dashboard, per-robot recording, photos and modules."""

import datetime
import re
from functools import cached_property

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import FormView, TemplateView, View

from core.mixins import (
    EditorRequiredMixin,
    HostRequiredMixin,
    LeagueScopedMixin,
    TournamentScopedMixin,
)
from core.models import Team
from core.nav import safe_next_url
from soccer.inspection import (
    MAC_PATTERN,
    day_bounds,
    ensure_robots,
    normalize_mac,
    team_inspection_status,
    tournament_today,
    tournament_tz,
)
from soccer.inspection_criteria import BOOL, NUMBER, template_for
from soccer.inspection_forms import (
    LeagueInspectionProfileForm,
    ModuleForm,
    RobotPhotoForm,
    build_inspection_form_class,
)
from soccer.models import (
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
    Module,
    Robot,
    RobotPhoto,
)


def _requested_date(request, today):
    """``?date=<ISO>`` or ``today`` when absent/junk."""
    try:
        return datetime.date.fromisoformat(request.GET.get("date") or "")
    except ValueError:
        return today


def _form_error_text(form):
    return "; ".join(e for errors in form.errors.values() for e in errors)


class LeagueInspectionProfileView(HostRequiredMixin, LeagueScopedMixin, FormView):
    template_name = "soccer/inspection/profile_form.html"
    form_class = LeagueInspectionProfileForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = LeagueInspectionProfile.objects.filter(league=self.league).first()
        return kwargs

    def form_valid(self, form):
        profile = form.save(commit=False)
        profile.league = self.league
        profile.save()
        messages.success(self.request, "Inspection profile saved.")
        return super().form_valid(form)

    def get_success_url(self):
        return self.url("soccer:inspection_dashboard")


class LeagueInspectionDashboardView(EditorRequiredMixin, LeagueScopedMixin, TemplateView):
    """Teams with their robots and the status for one day (today editable, others read-only)."""

    template_name = "soccer/inspection/dashboard.html"

    def get_context_data(self, **kwargs):
        today = tournament_today(self.tournament)
        view_date = _requested_date(self.request, today)
        rows = [
            {
                "team": team,
                "robots": list(ensure_robots(team)),
                "status": team_inspection_status(team, view_date),
            }
            for team in self.league.teams.order_by("name")
        ]
        return super().get_context_data(
            today=today,
            view_date=view_date,
            is_today=view_date == today,
            is_past=view_date < today,
            is_future=view_date > today,
            rows=rows,
            has_profile=hasattr(self.league, "inspection_profile"),
            **kwargs,
        )


class InspectionScanRobotView(EditorRequiredMixin, LeagueScopedMixin, View):
    """Resolve a scanned module MAC to the league's robot page, or bounce to the dashboard."""

    def get(self, request, *args, **kwargs):
        error = self._lookup_error(request.GET.get("mac_address", ""))
        if isinstance(error, str):
            messages.error(request, error)
            return redirect(self.url("soccer:inspection_dashboard"))
        robot = error
        return redirect(
            self.url("soccer:robot_inspection", team_pk=robot.team.pk, number=robot.number)
        )

    def _lookup_error(self, raw):
        """The robot for ``raw``, or the user-facing error string."""
        mac = normalize_mac(raw)
        if not re.fullmatch(MAC_PATTERN, mac):
            return "Scanned QR code is not a valid module MAC address."
        profile = getattr(self.league, "inspection_profile", None)
        if profile is None:
            return "League is not inspectable."
        module = (
            Module.objects.select_related("robot__team__league")
            .filter(tournament=self.tournament, mac_address__iexact=mac)
            .first()
        )
        if module is None:
            return f"No registered module with MAC {mac}."
        robot = module.robot
        if robot is None:
            return f"Module {mac} is registered but not assigned to a robot."
        if robot.team.league_id != self.league.id:
            return (
                f"Module {mac} belongs to {robot.team.league.abbrev}/{robot.team.name}, "
                "not this league."
            )
        if robot.number > profile.robots_per_team:
            return f"Module {mac} belongs to a robot outside this league's inspection profile."
        return robot


class _RobotScopedMixin(EditorRequiredMixin, LeagueScopedMixin):
    """Resolve the URL's robot within this league's profile; anything foreign 404s."""

    @cached_property
    def profile(self):
        profile = getattr(self.league, "inspection_profile", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    @cached_property
    def robot(self):
        # get_or_create only for numbers the profile fields, so an arbitrary URL
        # cannot mint a Robot row that would count as uninspected forever.
        number = self.kwargs["number"]
        if not 1 <= number <= self.profile.robots_per_team:
            raise Http404("No such robot in this league's inspection profile.")
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        robot, _ = Robot.objects.get_or_create(team=team, number=number)
        return robot

    def redirect_to_robot(self):
        return redirect(
            self.url(
                "soccer:robot_inspection",
                team_pk=self.kwargs["team_pk"],
                number=self.kwargs["number"],
            )
        )

    def other_robot_numbers(self):
        """Sibling robot numbers for the one-tap switcher (rows are minted only when visited)."""
        return [n for n in range(1, self.profile.robots_per_team + 1) if n != self.robot.number]


class RobotInspectionView(_RobotScopedMixin, TemplateView):
    """Record today's inspection for one robot; ``?date=`` shows another day read-only."""

    template_name = "soccer/inspection/robot.html"
    readonly_template_name = "soccer/inspection/robot_readonly.html"

    def get(self, request, *args, **kwargs):
        today = tournament_today(self.tournament)
        view_date = _requested_date(request, today)
        if view_date != today:
            return self._render_readonly(request, view_date, today)
        form_class = build_inspection_form_class(self.profile.category)
        return self._render(request, form_class(initial=self._initial_from_today(today)))

    def post(self, request, *args, **kwargs):
        form = build_inspection_form_class(self.profile.category)(request.POST)
        if not form.is_valid():
            return self._render(request, form)
        today = tournament_today(self.tournament)
        with transaction.atomic():
            inspection, _ = Inspection.objects.update_or_create(
                robot=self.robot,
                inspection_date=today,
                defaults={
                    "result": form.cleaned_data["result"],
                    "notes": form.cleaned_data.get("notes", ""),
                    "inspected_by": request.user,
                },
            )
            for crit in template_for(self.profile.category):
                raw = form.cleaned_data.get(f"crit_{crit.key}")
                value_number = raw if crit.kind == NUMBER else None
                value_bool = raw if crit.kind == BOOL else None
                InspectionMeasurement.objects.update_or_create(
                    inspection=inspection,
                    criterion_key=crit.key,
                    defaults={
                        "value_number": value_number,
                        "value_bool": value_bool,
                        "passed": crit.evaluate(value_number=value_number, value_bool=value_bool),
                    },
                )
            # Adopt photos taken earlier today before this record existed. Per-row
            # save() so the auditlog signal fires (queryset update() would skip it).
            day_start, day_end = day_bounds(today, tournament_tz(self.tournament))
            for photo in self.robot.photos.filter(
                inspection__isnull=True, created_at__gte=day_start, created_at__lt=day_end
            ):
                photo.inspection = inspection
                photo.save(update_fields=["inspection"])
        messages.success(request, f"Inspection saved for robot {self.robot.number}.")
        return redirect(self.url("soccer:inspection_dashboard"))

    def _initial_from_today(self, today):
        inspection = self.robot.inspections.filter(inspection_date=today).first()
        if inspection is None:
            return {}
        initial = {"result": inspection.result, "notes": inspection.notes}
        for m in inspection.measurements.all():
            value = m.value_number if m.value_number is not None else m.value_bool
            if value is not None:
                initial[f"crit_{m.criterion_key}"] = value
        return initial

    def _render(self, request, form):
        context = self.get_context_data(
            robot=self.robot,
            team=self.robot.team,
            form=form,
            today=tournament_today(self.tournament),
            photos=self.robot.photos.all(),
            modules=self.robot.modules.order_by("mac_address"),
            module_form=ModuleForm(),
            unassigned_modules=Module.objects.filter(
                tournament=self.tournament, robot__isnull=True
            ).order_by("mac_address"),
            other_robots=self.other_robot_numbers(),
        )
        return render(request, self.template_name, context)

    def _render_readonly(self, request, view_date, today):
        inspection = self.robot.inspections.filter(inspection_date=view_date).first()
        measurements = (
            {m.criterion_key: m for m in inspection.measurements.all()} if inspection else {}
        )
        context = self.get_context_data(
            robot=self.robot,
            team=self.robot.team,
            inspection=inspection,
            crit_rows=[
                {"crit": crit, "measurement": measurements.get(crit.key)}
                for crit in template_for(self.profile.category)
            ],
            photos=inspection.photos.all() if inspection else [],
            view_date=view_date,
            today=today,
            is_past=view_date < today,
            other_robots=self.other_robot_numbers(),
        )
        return render(request, self.readonly_template_name, context)


class RobotPhotoUploadView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        form = RobotPhotoForm(request.POST, request.FILES)
        if form.is_valid():
            photo = form.save(commit=False)
            photo.robot = self.robot
            photo.uploaded_by = request.user
            photo.inspection = self.robot.inspections.filter(
                inspection_date=tournament_today(self.tournament)
            ).first()
            photo.save()
            messages.success(request, "Photo uploaded.")
        else:
            messages.error(request, f"Could not upload photo: {_form_error_text(form)}")
        return self.redirect_to_robot()


class RobotPhotoServeView(_RobotScopedMixin, View):
    """Stream a photo behind the editor gate; MEDIA_URL is not served in production."""

    def get(self, request, *args, **kwargs):
        photo = get_object_or_404(RobotPhoto, pk=self.kwargs["photo_pk"], robot=self.robot)
        try:
            return FileResponse(photo.image.open("rb"))
        except FileNotFoundError as exc:
            raise Http404("Photo file is missing from storage.") from exc


class RobotPhotoDeleteView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        photo = get_object_or_404(RobotPhoto, pk=self.kwargs["photo_pk"], robot=self.robot)
        photo.delete()  # storage cleanup runs in RobotPhoto's post_delete receiver
        messages.success(request, "Photo deleted.")
        return self.redirect_to_robot()


def _save_module(module) -> bool:
    """Save, absorbing the duplicate-MAC race the form check cannot catch; False on loss."""
    try:
        with transaction.atomic():
            module.save()
    except IntegrityError:
        return False
    return True


class RobotModuleRegisterView(_RobotScopedMixin, View):
    """Register a new module directly assigned to this robot."""

    def post(self, request, *args, **kwargs):
        form = ModuleForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            messages.error(request, f"Could not register module: {_form_error_text(form)}")
        else:
            module = form.save(commit=False)
            module.tournament = self.tournament
            module.robot = self.robot
            if _save_module(module):
                messages.success(request, f"Module {module.mac_address} registered.")
            else:
                messages.error(request, ModuleForm.DUPLICATE_MAC_ERROR)
        return self.redirect_to_robot()


class RobotModuleAttachView(_RobotScopedMixin, View):
    """Assign an existing unassigned module to this robot."""

    def post(self, request, *args, **kwargs):
        module = get_object_or_404(
            Module,
            pk=request.POST.get("module_pk"),
            tournament=self.tournament,
            robot__isnull=True,
        )
        module.robot = self.robot
        module.save()
        messages.success(request, f"Module {module.mac_address} assigned.")
        return self.redirect_to_robot()


class RobotModuleDetachView(_RobotScopedMixin, View):
    """Return a module to the tournament's unassigned pool."""

    def post(self, request, *args, **kwargs):
        module = get_object_or_404(Module, pk=self.kwargs["module_pk"], robot=self.robot)
        module.robot = None
        module.save()
        messages.success(request, f"Module {module.mac_address} detached.")
        return self.redirect_to_robot()


class _ModuleFormView(EditorRequiredMixin, TournamentScopedMixin, View):
    """GET renders ``form_class`` for a module; POST saves it, surfacing a duplicate MAC."""

    template_name = None
    module = None

    def get_form(self, data=None):
        return ModuleForm(data=data, instance=self.module, tournament=self.tournament)

    def success_url(self):
        return self.url("soccer:inspection_modules")

    def success_message(self, module):
        return "Module saved."

    def render_form(self, form):
        return render(self.request, self.template_name, self.get_context_data(form=form))

    def get(self, request, *args, **kwargs):
        return self.render_form(self.get_form())

    def post(self, request, *args, **kwargs):
        form = self.get_form(request.POST)
        if form.is_valid():
            module = form.save(commit=False)
            module.tournament = self.tournament
            if _save_module(module):
                messages.success(request, self.success_message(module))
                return redirect(self.success_url())
            form.add_error("mac_address", ModuleForm.DUPLICATE_MAC_ERROR)
        return self.render_form(form)


class ModuleRegistryView(_ModuleFormView):
    """Tournament-wide module inventory; robot assignment lives on the robot page."""

    template_name = "soccer/inspection/modules.html"

    def get_context_data(self, **kwargs):
        modules = Module.objects.filter(tournament=self.tournament).select_related("robot__team")
        return super().get_context_data(modules=modules, **kwargs)


class ModuleEditView(_ModuleFormView):
    """Edit a module's MAC / type / label; ``?next=`` (validated) returns to the opener."""

    template_name = "soccer/inspection/module_edit.html"

    @cached_property
    def module(self):
        return get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)

    def success_url(self):
        return safe_next_url(self.request) or self.url("soccer:inspection_modules")

    def success_message(self, module):
        return f"Module {module.mac_address} updated."

    def get_context_data(self, **kwargs):
        return super().get_context_data(module=self.module, back_url=self.success_url(), **kwargs)


class ModuleDeleteView(EditorRequiredMixin, TournamentScopedMixin, View):
    def post(self, request, *args, **kwargs):
        module = get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)
        module.delete()
        messages.success(request, "Module deleted.")
        return redirect(self.url("soccer:inspection_modules"))
