"""Rescue setup views: league and stage landings, stage creation and stage status."""

from django.contrib import messages
from django.db import transaction
from django.db.models import Max
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.generic import TemplateView, View
from django.views.generic.edit import CreateView

from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    StageScopedMixin,
)
from core.models import Field, League
from core.roles import Cap
from core.web.crud import FailedSaveStatusMixin
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LABELS
from rescue.forms import RescueStageForm, RescueStageStatusForm
from rescue.judge import screen as judge_screen
from rescue.models import RescueRun
from rescue.rules.views import rules_card
from rescue.views.guards import (
    _is_map_stage,
    _is_run_stage,
    _is_technical_challenge_stage,
    _require_rescue_league,
    _require_rescue_stage,
)


class RescueStageLandingView(PublicOrMemberMixin, StageScopedMixin, TemplateView):
    """Rescue stage hub: a lightweight summary linking out to the Maps and Runs pages, instead
    of the single cluttered list the source CMS used (migration plan Phase 3a-C/D).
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
                "status_form": RescueStageStatusForm(instance=stage),
            }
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
            if has_maps and ctx["rules"] and ctx["rules"]["rule_set"]:
                ctx["judge_todos"] = judge_screen.todos_for(stage)
        elif is_technical_challenge_stage:
            ctx["technical_challenge_team_count"] = league.teams.count()
        return ctx


class RescueStageStatusView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, StageScopedMixin, View
):
    """Set a Rescue stage's status (Draft, Open, Complete) from its stage page (hosts and the
    rescue committee). The change is audited like any other ``Stage`` save."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def locked_post(self, request, *args, **kwargs):
        stage = _require_rescue_stage(self.stage)
        form = RescueStageStatusForm(request.POST, instance=stage)
        latest = reverse(
            "rescue:stage",
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )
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
        return redirect(
            "rescue:stage",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
            pk=self.object.pk,
        )
