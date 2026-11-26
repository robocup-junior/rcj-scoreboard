"""Rescue setup views: tournament-wide rounds and fields, league and stage
landings, and stage creation."""

from django.contrib import messages
from django.db import transaction
from django.db.models import Max, ProtectedError
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, View
from django.views.generic.edit import CreateView

from core.archive import TournamentArchived, lock_tournament
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    StageScopedMixin,
    archived_response,
)
from core.models import League
from core.roles import Cap, Sport
from core.web.crud import FailedSaveStatusMixin
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LABELS
from rescue.forms import RescueFieldForm, RescueRoundForm, RescueStageForm
from rescue.models import RescueField, RescueRound, RescueRun
from rescue.views.guards import (
    _is_map_stage,
    _is_run_stage,
    _is_technical_challenge_stage,
    _require_rescue_league,
    _require_rescue_stage,
)


class RescueRoundListView(CapabilityRequiredMixin, TemplateView):
    """Tournament-wide Round management (Common -> Rounds card target)."""

    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE

    template_name = "rescue/rounds.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["rounds"] = RescueRound.objects.filter(tournament=self.tournament).order_by("name")
        ctx["form"] = kwargs.get("form") or RescueRoundForm(tournament=self.tournament)
        return ctx

    def post(self, request, *args, **kwargs):
        # Re-checks the archive on the locked tournament row (#213).
        with transaction.atomic():
            try:
                lock_tournament(self.tournament.pk)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
            form = RescueRoundForm(request.POST, tournament=self.tournament)
            if form.is_valid():
                form.save()
                messages.success(request, "Round added.")
                return redirect("rescue:rounds", slug=self.tournament.slug)
        return self.render_to_response(self.get_context_data(form=form), status=400)


class RescueRoundDeleteView(CapabilityRequiredMixin, View):
    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE

    def post(self, request, *args, **kwargs):
        round_ = get_object_or_404(RescueRound, pk=kwargs["pk"], tournament=self.tournament)
        try:
            round_.delete()
        except ProtectedError:
            messages.error(request, "Rounds used by a run cannot be deleted.")
        else:
            messages.success(request, "Round deleted.")
        return redirect("rescue:rounds", slug=self.tournament.slug)


class RescueFieldListView(CapabilityRequiredMixin, TemplateView):
    """Tournament-wide Field management (Common -> Fields card target)."""

    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE

    template_name = "rescue/fields.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["fields"] = RescueField.objects.filter(tournament=self.tournament).order_by("name")
        ctx["form"] = kwargs.get("form") or RescueFieldForm(tournament=self.tournament)
        return ctx

    def post(self, request, *args, **kwargs):
        # Re-checks the archive on the locked tournament row (#213).
        with transaction.atomic():
            try:
                lock_tournament(self.tournament.pk)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
            form = RescueFieldForm(request.POST, tournament=self.tournament)
            if form.is_valid():
                form.save()
                messages.success(request, "Field added.")
                return redirect("rescue:fields", slug=self.tournament.slug)
        return self.render_to_response(self.get_context_data(form=form), status=400)


class RescueFieldDeleteView(CapabilityRequiredMixin, View):
    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE

    def post(self, request, *args, **kwargs):
        field = get_object_or_404(RescueField, pk=kwargs["pk"], tournament=self.tournament)
        try:
            field.delete()
        except ProtectedError:
            messages.error(request, "Fields used by a run cannot be deleted.")
        else:
            messages.success(request, "Field deleted.")
        return redirect("rescue:fields", slug=self.tournament.slug)


class RescueLeagueLandingView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    """Rescue landing page scoped to one scoreboard League."""

    template_name = "rescue/league.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        league = _require_rescue_league(self.league)
        stages = list(league.stages.filter(league_app=RESCUE_APP_LABEL).order_by("order", "name"))
        for stage in stages:
            stage.rescue_type_label = RESCUE_STAGE_TYPE_LABELS.get(
                stage.stage_type, stage.stage_type
            )
        ctx.update(
            {
                "tournament": self.tournament,
                "league": league,
                "stages": stages,
            }
        )
        return ctx


class RescueStageLandingView(PublicOrMemberMixin, StageScopedMixin, TemplateView):
    """Rescue stage hub: a lightweight summary linking out to the Maps
    list, Schedule generator, and Run overview sub-sites, instead of the
    single cluttered list the source CMS used (migration plan Phase 3a-C/D).
    """

    template_name = "rescue/stage.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = _require_rescue_stage(self.stage)
        league = _require_rescue_league(self.league)
        is_run_stage = _is_run_stage(stage)
        has_maps = _is_map_stage(stage)
        is_technical_challenge_stage = _is_technical_challenge_stage(stage)
        ctx.update(
            {
                "tournament": self.tournament,
                "league": league,
                "stage": stage,
                "stage_type_label": RESCUE_STAGE_TYPE_LABELS.get(
                    stage.stage_type, stage.stage_type
                ),
                "is_run_stage": is_run_stage,
                "has_maps": has_maps,
                "is_technical_challenge_stage": is_technical_challenge_stage,
            }
        )
        if is_run_stage:
            ctx["run_count"] = RescueRun.objects.filter(stage=stage).count()
            ctx["field_count"] = RescueField.objects.filter(tournament=league.tournament_id).count()
            ctx["round_count"] = RescueRound.objects.filter(tournament=league.tournament_id).count()
            if has_maps:
                ctx["map_count"] = stage.rescue_maps.count()
        elif is_technical_challenge_stage:
            ctx["technical_challenge_team_count"] = league.teams.count()
        return ctx


class RescueStageCreateView(
    CapabilityRequiredMixin, LeagueScopedMixin, FailedSaveStatusMixin, CreateView
):
    """Rescue Stage creation (hosts and the rescue committee).

    Core's StageForm remains soccer-owned because it writes SoccerStageConfig.
    Rescue stages use the same core Stage table but set ``league_app='rescue'``
    and defer Rescue-specific config rows until the relevant CMS slice lands.
    """

    required_caps = Cap.LEAGUE_CONFIGURE

    form_class = RescueStageForm
    template_name = "rescue/stage_form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        league = _require_rescue_league(self.league)
        ctx.update(
            {
                "tournament": self.tournament,
                "league": league,
                "form_title": f"New Rescue stage in {league.abbrev}",
                "submit_label": "Create",
            }
        )
        return ctx

    def form_valid(self, form):
        league = _require_rescue_league(self.league)
        form.instance.league = league
        form.instance.league_app = RESCUE_APP_LABEL
        with transaction.atomic():
            lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
            League.objects.select_for_update().filter(pk=league.pk).get()
            current_max = league.stages.aggregate(m=Max("order"))["m"] or 0
            form.instance.order = current_max + 1
            self.object = form.save()
        return redirect(
            "rescue:stage",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
            pk=self.object.pk,
        )
