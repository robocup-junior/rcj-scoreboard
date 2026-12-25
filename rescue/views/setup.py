"""Rescue setup views: league and stage landings, stage creation and stage status."""

from django.contrib import messages
from django.db import transaction
from django.db.models import Max
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.generic import TemplateView, View
from django.views.generic.edit import CreateView

from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
)
from core.models import Field, League
from core.roles import Cap
from core.web.crud import FailedSaveStatusMixin
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LABELS,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.forms import RescueStageForm, RescueStageStatusForm
from rescue.models import MAP_STAGE_TYPES, RUN_STAGE_TYPES, RescueRun
from rescue.rules.views import rules_card
from rescue.views.base import RescueStagePage


class RescueStageLandingView(PublicOrMemberMixin, RescueStagePage, TemplateView):
    """A stage's own page: a summary linking to its Maps, Runs, Ranking and Rules pages."""

    template_name = "rescue/stage.html"

    def get_context_data(self, **kwargs):
        stage, league = self.stage, self.league
        is_run_stage = stage.stage_type in RUN_STAGE_TYPES
        has_maps = stage.stage_type in MAP_STAGE_TYPES
        is_technical_challenge_stage = stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
        ctx = super().get_context_data(
            **kwargs,
            stage_type_label=RESCUE_STAGE_TYPE_LABELS.get(stage.stage_type, stage.stage_type),
            is_run_stage=is_run_stage,
            has_maps=has_maps,
            is_technical_challenge_stage=is_technical_challenge_stage,
            status_form=RescueStageStatusForm(instance=stage),
        )
        if is_run_stage:
            ctx["run_count"] = RescueRun.objects.filter(stage=stage).count()
            ctx["field_count"] = Field.objects.filter(
                tournament=league.tournament_id, group=Field.Group.RESCUE
            ).count()
            ctx["round_count"] = stage.rescue_rounds.count()
            if has_maps:
                ctx["map_count"] = stage.rescue_maps.count()
            ctx["rules"] = rules_card(stage, self.staff.caps(league))
        elif is_technical_challenge_stage:
            ctx["technical_challenge_team_count"] = league.teams.count()
        return ctx


class RescueStageStatusView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, RescueStagePage, View
):
    """Set a Rescue stage's status (Draft, Open, Complete) from its stage page (hosts and the
    rescue committee). The change is audited like any other ``Stage`` save."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def locked_post(self, request, *args, **kwargs):
        stage = self.stage
        form = RescueStageStatusForm(request.POST, instance=stage)
        latest = self.url("rescue:stage")
        if form.is_valid():
            if form.has_changed():
                stage.save(update_fields=["status"])
            messages.success(request, f"Status: {stage.get_status_display()}.")
        elif form.stale:
            return render(
                request, "crud/conflict.html", {"form": form, "latest_url": latest}, status=409
            )
        else:
            messages.error(request, "Pick Draft, Open or Complete.")
        return redirect(latest)


class RescueStageCreateView(
    CapabilityRequiredMixin, LeagueScopedMixin, FailedSaveStatusMixin, CreateView
):
    """Rescue Stage creation (hosts and the rescue committee)."""

    required_caps = Cap.LEAGUE_CONFIGURE

    form_class = RescueStageForm
    template_name = "rescue/stage_form.html"

    def get_form(self, form_class=None):
        if self.league.league_type != League.Type.RESCUE:
            raise Http404
        return super().get_form(form_class)

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            **kwargs,
            form_title=f"New Rescue stage in {self.league.abbrev}",
            submit_label="Create",
        )

    def form_valid(self, form):
        league = self.league
        form.instance.league = league
        form.instance.league_app = RESCUE_APP_LABEL
        with transaction.atomic():
            lock_tournament(self.tournament.pk)  # re-checks the archive
            League.objects.select_for_update().filter(pk=league.pk).get()
            same = league.stages.filter(name=form.cleaned_data["name"]).first()
            if same is not None and same.stage_type != form.instance.stage_type:
                form.add_error("name", "This league already has a stage with this name.")
                return self.form_invalid(form)
            if same is not None:
                self.object = same  # a double click: open the stage the first click made
            else:
                current_max = league.stages.aggregate(m=Max("order"))["m"] or 0
                form.instance.order = current_max + 1
                self.object = form.save()
        return redirect(self.url("rescue:stage", pk=self.object.pk))
