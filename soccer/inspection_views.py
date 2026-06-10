"""Views for the soccer robot inspection feature."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.generic import FormView, TemplateView

from core.mixins import EditorRequiredMixin, HostRequiredMixin, _LeagueScopedMixin
from soccer.inspection import ensure_robots, team_inspection_status, tournament_today
from soccer.inspection_criteria import BOOL, NUMBER, template_for
from soccer.inspection_forms import (
    LeagueInspectionProfileForm,
    build_inspection_form_class,
)
from soccer.models import (
    Inspection,
    InspectionMeasurement,
    LeagueInspectionProfile,
    Robot,
)


class LeagueInspectionProfileView(HostRequiredMixin, _LeagueScopedMixin, FormView):
    """Create or edit a league's inspection profile. Host-only (config)."""

    template_name = "soccer/inspection/profile_form.html"
    form_class = LeagueInspectionProfileForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = LeagueInspectionProfile.objects.filter(
            league=self.get_league()
        ).first()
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

        rows = []
        for team in league.teams.order_by("name"):
            robots = list(ensure_robots(team))
            rows.append(
                {
                    "team": team,
                    "robots": robots,
                    "status": team_inspection_status(team, today),
                }
            )

        ctx["tournament"] = self.tournament
        ctx["league"] = league
        ctx["today"] = today
        ctx["rows"] = rows
        ctx["has_profile"] = hasattr(league, "inspection_profile")
        return ctx


class RobotInspectionView(EditorRequiredMixin, _LeagueScopedMixin, TemplateView):
    """Record today's inspection for one robot. Host+Editor."""

    template_name = "soccer/inspection/robot.html"

    def _get_profile(self):
        league = self.get_league()
        profile = getattr(league, "inspection_profile", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    def _get_robot(self):
        # Scope the team to this league/tournament to prevent cross-tournament
        # access (a team pk from another tournament must 404, not leak).
        from core.models import Team

        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.get_league())
        robot, _ = Robot.objects.get_or_create(team=team, number=self.kwargs["number"])
        return robot

    def get(self, request, *args, **kwargs):
        profile = self._get_profile()
        robot = self._get_robot()
        form_class = build_inspection_form_class(profile.category)
        form = form_class(initial=self._initial_from_existing(robot))
        return self._render(request, profile, robot, form)

    def post(self, request, *args, **kwargs):
        profile = self._get_profile()
        robot = self._get_robot()
        form_class = build_inspection_form_class(profile.category)
        form = form_class(request.POST)
        if not form.is_valid():
            return self._render(request, profile, robot, form)

        today = tournament_today(self.tournament)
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
            },
        )
