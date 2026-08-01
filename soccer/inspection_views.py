"""Views for the soccer robot inspection feature."""

import datetime
import re

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import FormView, TemplateView, View

from core.mixins import (
    EditorRequiredMixin,
    HostRequiredMixin,
    _LeagueScopedMixin,
    _TournamentScopedMixin,
)
from core.scopes import can_edit_tournament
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


class LeagueInspectionProfileView(HostRequiredMixin, _LeagueScopedMixin, FormView):
    """Create or edit a league's inspection profile. Host-only (config)."""

    template_name = "soccer/inspection/profile_form.html"
    form_class = LeagueInspectionProfileForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        league = self.get_league()
        if not LeagueInspectionProfile.category_choices_for_league_type(
            league.league_type
        ):
            raise Http404("League is not inspectable.")
        kwargs["league"] = league
        kwargs["instance"] = LeagueInspectionProfile.objects.filter(league=league).first()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        return ctx

    def form_valid(self, form):
        profile = form.save(commit=False)
        profile.league = self.get_league()
        profile.save()
        messages.success(self.request, "Inspection profile saved.")
        return super().form_valid(form)

    def get_success_url(self):
        return reverse(
            "soccer:inspection_dashboard",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )


class LeagueInspectionDashboardView(EditorRequiredMixin, _LeagueScopedMixin, TemplateView):
    """Teams in a league with each team's robots and today's status."""

    template_name = "soccer/inspection/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        league = self.get_league()
        today = tournament_today(self.tournament)

        # Recording stays today-only, but the dashboard can show any date
        # via ?date=<ISO>: past days as read-only history, future days as
        # a read-only "upcoming" preview (everything Pending until that
        # day arrives). Only today is editable — see is_today below, which
        # gates the robot recording links. Mirror MatchResultsEntryView's
        # tolerant parsing: junk/absent falls back to today (no error).
        view_date = today
        date_raw = self.request.GET.get("date")
        if date_raw:
            try:
                view_date = datetime.date.fromisoformat(date_raw)
            except ValueError:
                view_date = today

        rows = []
        # Editor-only admin page at league scale (tens of teams): the
        # per-team ensure_robots + team_inspection_status queries are an
        # accepted N+1 here, not worth prefetch complexity.
        for team in league.teams.order_by("name"):
            robots = list(ensure_robots(team))
            rows.append(
                {
                    "team": team,
                    "robots": robots,
                    "status": team_inspection_status(team, view_date),
                }
            )

        ctx["tournament"] = self.tournament
        ctx["league"] = league
        ctx["today"] = today
        ctx["view_date"] = view_date
        ctx["is_today"] = view_date == today
        ctx["is_past"] = view_date < today
        ctx["is_future"] = view_date > today
        ctx["rows"] = rows
        ctx["has_profile"] = hasattr(league, "inspection_profile")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        return ctx


class InspectionScanRobotView(EditorRequiredMixin, _LeagueScopedMixin, View):
    """Resolve a scanned module MAC to the current league's robot page."""

    def get(self, request, *args, **kwargs):
        league = self.get_league()
        dashboard = self._dashboard_redirect()
        raw = request.GET.get("mac_address", "")
        mac = normalize_mac(raw)
        if not re.fullmatch(MAC_PATTERN, mac):
            messages.error(request, "Scanned QR code is not a valid module MAC address.")
            return dashboard

        profile = getattr(league, "inspection_profile", None)
        if profile is None:
            messages.error(request, "League is not inspectable.")
            return dashboard

        module = (
            Module.objects.select_related("robot", "robot__team", "robot__team__league")
            .filter(tournament=self.tournament, mac_address__iexact=mac)
            .first()
        )
        if module is None:
            messages.error(request, f"No registered module with MAC {mac}.")
            return dashboard
        if module.robot is None:
            messages.error(request, f"Module {mac} is registered but not assigned to a robot.")
            return dashboard

        robot = module.robot
        if robot.team.league_id != league.id:
            messages.error(
                request,
                f"Module {mac} belongs to {robot.team.league.abbrev}/{robot.team.name}, "
                "not this league.",
            )
            return dashboard
        if robot.number > profile.robots_per_team:
            messages.error(
                request,
                f"Module {mac} belongs to a robot outside this league's inspection profile.",
            )
            return dashboard

        return redirect(
            "soccer:robot_inspection",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
            team_pk=robot.team.pk,
            number=robot.number,
        )

    def _dashboard_redirect(self):
        return redirect(
            "soccer:inspection_dashboard",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )


class _RobotScopedMixin(EditorRequiredMixin, _LeagueScopedMixin):
    """Resolve a robot scoped to the league/tournament; reject cross-scope."""

    def _get_profile(self):
        league = self.get_league()
        profile = getattr(league, "inspection_profile", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    def get_robot(self):
        # Scope the team to this league/tournament so a foreign team pk 404s
        # rather than leaking. The robot row may not exist yet (the dashboard
        # auto-creates them on first visit), so get_or_create it here too —
        # consistent with ensure_robots idempotency — but only for numbers
        # the league profile actually fields: an arbitrary URL number must
        # not mint a permanent Robot row that team_inspection_status would
        # forever count as uninspected.
        from core.models import Team

        profile = self._get_profile()
        number = self.kwargs["number"]
        if not 1 <= number <= profile.robots_per_team:
            raise Http404("No such robot in this league's inspection profile.")
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.get_league())
        robot, _ = Robot.objects.get_or_create(team=team, number=number)
        return robot

    def _redirect_to_robot(self):
        return redirect(
            "soccer:robot_inspection",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            team_pk=self.kwargs["team_pk"],
            number=self.kwargs["number"],
        )


class RobotInspectionView(_RobotScopedMixin, TemplateView):
    """Record today's inspection for one robot (editable), or view a
    past day's record read-only via ?date=<ISO>. Host+Editor."""

    template_name = "soccer/inspection/robot.html"
    readonly_template_name = "soccer/inspection/robot_readonly.html"

    def get(self, request, *args, **kwargs):
        profile = self._get_profile()
        robot = self.get_robot()
        today = tournament_today(self.tournament)
        view_date = self._view_date(today)
        if view_date != today:
            # Recording is today-only; other days are shown read-only so a
            # historical record can be inspected without risking an edit to
            # today's row.
            return self._render_readonly(request, profile, robot, view_date, today)
        form_class = build_inspection_form_class(profile.category)
        form = form_class(initial=self._initial_from_existing(robot))
        return self._render(request, profile, robot, form)

    def _view_date(self, today):
        raw = self.request.GET.get("date")
        if not raw:
            return today
        try:
            return datetime.date.fromisoformat(raw)
        except ValueError:
            return today

    def _render_readonly(self, request, profile, robot, view_date, today):
        inspection = robot.inspections.filter(inspection_date=view_date).first()
        measurements = (
            {m.criterion_key: m for m in inspection.measurements.all()} if inspection else {}
        )
        crit_rows = [
            {"crit": crit, "measurement": measurements.get(crit.key)}
            for crit in template_for(profile.category)
        ]
        return render(
            request,
            self.readonly_template_name,
            {
                "tournament": self.tournament,
                "league": self.get_league(),
                "robot": robot,
                "team": robot.team,
                "inspection": inspection,
                "crit_rows": crit_rows,
                "photos": inspection.photos.all() if inspection else [],
                "view_date": view_date,
                "today": today,
                "is_past": view_date < today,
                "other_robots": self._other_robot_numbers(profile, robot),
            },
        )

    def post(self, request, *args, **kwargs):
        profile = self._get_profile()
        robot = self.get_robot()
        form_class = build_inspection_form_class(profile.category)
        form = form_class(request.POST)
        if not form.is_valid():
            return self._render(request, profile, robot, form)

        today = tournament_today(self.tournament)
        # One atomic write: without it the Inspection row commits before
        # the per-criterion measurements, so a mid-loop failure would show
        # the new result alongside stale or missing measurements.
        with transaction.atomic():
            inspection, _ = Inspection.objects.update_or_create(
                robot=robot,
                inspection_date=today,
                defaults={
                    "result": form.cleaned_data["result"],
                    "notes": form.cleaned_data.get("notes", ""),
                    "inspected_by": request.user,
                },
            )
            self._save_measurements(inspection, profile, form)
            # Adopt photos uploaded earlier today that predate this
            # inspection row: the upload view can only tag an inspection
            # that already exists, and the natural workflow (photograph
            # first, record results after) would otherwise leave them
            # at inspection=None — invisible on the read-only history
            # page, which lists inspection.photos only. Per-row save()
            # rather than queryset .update(): RobotPhoto is
            # auditlog-registered and update() skips save signals, which
            # would leave the photo-becomes-evidence change without a
            # LogEntry; the count is a handful of same-day photos.
            day_start, day_end = day_bounds(today, tournament_tz(self.tournament))
            adoptable = robot.photos.filter(
                inspection__isnull=True,
                created_at__gte=day_start,
                created_at__lt=day_end,
            )
            for photo in adoptable:
                photo.inspection = inspection
                photo.save(update_fields=["inspection"])
        messages.success(request, f"Inspection saved for robot {robot.number}.")
        return redirect(
            "soccer:inspection_dashboard",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )

    def _save_measurements(self, inspection, profile, form):
        for crit in template_for(profile.category):
            raw = form.cleaned_data.get(f"crit_{crit.key}")
            value_number = raw if crit.kind == NUMBER else None
            value_bool = raw if crit.kind == BOOL else None
            passed = crit.evaluate(value_number=value_number, value_bool=value_bool)
            InspectionMeasurement.objects.update_or_create(
                inspection=inspection,
                criterion_key=crit.key,
                defaults={
                    "value_number": value_number,
                    "value_bool": value_bool,
                    "passed": passed,
                },
            )

    def _initial_from_existing(self, robot):
        today = tournament_today(self.tournament)
        inspection = robot.inspections.filter(inspection_date=today).first()
        if inspection is None:
            return {}
        initial = {"result": inspection.result, "notes": inspection.notes}
        for m in inspection.measurements.all():
            if m.value_number is not None:
                initial[f"crit_{m.criterion_key}"] = m.value_number
            elif m.value_bool is not None:
                initial[f"crit_{m.criterion_key}"] = m.value_bool
        return initial

    @staticmethod
    def _other_robot_numbers(profile, robot):
        # The team's sibling robots so the page can offer a one-tap jump to
        # them during inspection (e.g. Robot 1 -> Robot 2 and back). Returns
        # bare numbers, not Robot rows, so we don't mint rows for numbers the
        # referee never visits — the sibling row is get_or_create'd only when
        # the link is followed (see _RobotScopedMixin.get_robot).
        return [n for n in range(1, profile.robots_per_team + 1) if n != robot.number]

    def _render(self, request, profile, robot, form):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": self.get_league(),
                "robot": robot,
                "team": robot.team,
                "form": form,
                "today": tournament_today(self.tournament),
                "photos": robot.photos.all(),
                "modules": robot.modules.order_by("mac_address"),
                "module_form": ModuleForm(),
                "unassigned_modules": Module.objects.filter(
                    tournament=self.tournament, robot__isnull=True
                ).order_by("mac_address"),
                "other_robots": self._other_robot_numbers(profile, robot),
            },
        )


class RobotPhotoUploadView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        robot = self.get_robot()
        form = RobotPhotoForm(request.POST, request.FILES)
        if form.is_valid():
            photo = form.save(commit=False)
            photo.robot = robot
            photo.uploaded_by = request.user
            photo.inspection = robot.inspections.filter(
                inspection_date=tournament_today(self.tournament)
            ).first()
            photo.save()
            messages.success(request, "Photo uploaded.")
        else:
            # Surface the real validation error (missing/corrupt image,
            # over-size photo, over-long caption) instead of one
            # hardcoded guess.
            details = "; ".join(e for errors in form.errors.values() for e in errors)
            messages.error(request, f"Could not upload photo: {details}")
        return self._redirect_to_robot()


class RobotPhotoServeView(_RobotScopedMixin, View):
    """Stream a robot photo with the gallery page's editor/profile gate.

    Photos are private tournament content: a direct MEDIA_URL link would
    bypass authorization entirely, and production has no media route in
    the first place (WhiteNoise serves static only; rcj_scoreboard.urls
    mounts MEDIA_URL only under DEBUG). Serving through this view covers
    both."""

    def get(self, request, *args, **kwargs):
        robot = self.get_robot()
        photo = get_object_or_404(RobotPhoto, pk=self.kwargs["photo_pk"], robot=robot)
        try:
            # FileResponse closes the file and infers the content type
            # from the stored filename.
            return FileResponse(photo.image.open("rb"))
        except FileNotFoundError as exc:
            raise Http404("Photo file is missing from storage.") from exc


class RobotPhotoDeleteView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        robot = self.get_robot()
        photo = get_object_or_404(RobotPhoto, pk=self.kwargs["photo_pk"], robot=robot)
        # Storage cleanup happens in RobotPhoto's post_delete receiver,
        # which also covers admin deletes and FK cascades.
        photo.delete()
        messages.success(request, "Photo deleted.")
        return self._redirect_to_robot()


def _save_module(module) -> bool:
    """Save ``module``, absorbing the duplicate-MAC race.

    ModuleForm already rejects duplicates during validation, but two
    racing requests can both pass that check; the Upper("mac_address")
    functional unique constraint then raises IntegrityError on the
    loser. Returns False in that case so the caller can surface
    ModuleForm.DUPLICATE_MAC_ERROR through its own channel.
    """
    try:
        with transaction.atomic():
            module.save()
    except IntegrityError:
        return False
    return True


class RobotModuleRegisterView(_RobotScopedMixin, View):
    """Register a new module directly assigned to this robot."""

    def post(self, request, *args, **kwargs):
        robot = self.get_robot()
        form = ModuleForm(request.POST, tournament=self.tournament)
        if form.is_valid():
            module = form.save(commit=False)
            module.tournament = self.tournament
            module.robot = robot
            if _save_module(module):
                messages.success(request, f"Module {module.mac_address} registered.")
            else:
                messages.error(request, ModuleForm.DUPLICATE_MAC_ERROR)
        else:
            details = "; ".join(e for errors in form.errors.values() for e in errors)
            messages.error(request, f"Could not register module: {details}")
        return self._redirect_to_robot()


class RobotModuleAttachView(_RobotScopedMixin, View):
    """Assign an existing unassigned module to this robot."""

    def post(self, request, *args, **kwargs):
        robot = self.get_robot()
        module = get_object_or_404(
            Module,
            pk=request.POST.get("module_pk"),
            tournament=self.tournament,
            robot__isnull=True,
        )
        module.robot = robot
        module.save()
        messages.success(request, f"Module {module.mac_address} assigned.")
        return self._redirect_to_robot()


class RobotModuleDetachView(_RobotScopedMixin, View):
    """Return a module to the tournament's unassigned pool."""

    def post(self, request, *args, **kwargs):
        robot = self.get_robot()
        module = get_object_or_404(Module, pk=self.kwargs["module_pk"], robot=robot)
        module.robot = None
        module.save()
        messages.success(request, f"Module {module.mac_address} detached.")
        return self._redirect_to_robot()


class ModuleRegistryView(EditorRequiredMixin, _TournamentScopedMixin, View):
    """Tournament-wide module inventory: register identities, see
    assignments. Assigning to a robot happens on the robot's inspection
    page, where the robot is unambiguous."""

    template_name = "soccer/inspection/modules.html"

    def _render(self, request, form):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "form": form,
                "modules": Module.objects.filter(tournament=self.tournament).select_related(
                    "robot", "robot__team"
                ),
            },
        )

    def get(self, request, *args, **kwargs):
        return self._render(request, ModuleForm())

    def post(self, request, *args, **kwargs):
        form = ModuleForm(data=request.POST, tournament=self.tournament)
        if not form.is_valid():
            return self._render(request, form)

        module = form.save(commit=False)
        module.tournament = self.tournament
        if not _save_module(module):
            form.add_error("mac_address", ModuleForm.DUPLICATE_MAC_ERROR)
            return self._render(request, form)
        messages.success(request, "Module saved.")
        return redirect("soccer:inspection_modules", slug=self.tournament.slug)


class ModuleEditView(EditorRequiredMixin, _TournamentScopedMixin, View):
    """Edit a module's MAC / type / label. Robot assignment is left
    untouched here — it is managed from the robot inspection page."""

    template_name = "soccer/inspection/module_edit.html"

    def _module(self):
        return get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)

    def _back_url(self):
        # Return to wherever the edit was opened from (registry or a robot
        # page), falling back to the registry. Validated so ?next= cannot
        # redirect off-site.
        registry = reverse("soccer:inspection_modules", kwargs={"slug": self.tournament.slug})
        nxt = self.request.POST.get("next") or self.request.GET.get("next")
        if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={self.request.get_host()}):
            return nxt
        return registry

    def _render(self, request, form, module):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "module": module,
                "form": form,
                "back_url": self._back_url(),
            },
        )

    def get(self, request, *args, **kwargs):
        module = self._module()
        return self._render(request, ModuleForm(instance=module), module)

    def post(self, request, *args, **kwargs):
        module = self._module()
        form = ModuleForm(data=request.POST, instance=module)
        if not form.is_valid():
            return self._render(request, form, module)
        if not _save_module(form.save(commit=False)):
            form.add_error("mac_address", ModuleForm.DUPLICATE_MAC_ERROR)
            return self._render(request, form, module)
        messages.success(request, f"Module {module.mac_address} updated.")
        return redirect(self._back_url())


class ModuleDeleteView(EditorRequiredMixin, _TournamentScopedMixin, View):
    def post(self, request, *args, **kwargs):
        module = get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)
        module.delete()
        messages.success(request, "Module deleted.")
        return redirect("soccer:inspection_modules", slug=self.tournament.slug)
