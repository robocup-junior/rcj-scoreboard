"""Stage create / edit / delete / reorder views (host-only)."""

from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic.edit import CreateView, UpdateView

from core.crud import ConfirmDeleteView, FormPageMixin
from core.forms.tournament import StageForm
from core.mixins import HostRequiredMixin, LeagueScopedMixin, StageScopedMixin
from core.models import League, Stage
from core.views.league import _fixture_summaries, format_suggestion_inputs, next_stage_ready
from core.views.ordering import AppendOrderMixin, ReorderMixin
from soccer.format_suggestions import suggest_formats
from soccer.models import SOCCER_LEAGUE_APP, STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig


class _StageOrderMixin:
    def order_parent(self):
        return self.league

    def order_siblings(self):
        return self.league.stages.all()


def _league_url(view) -> str:
    kwargs = {"slug": view.tournament.slug, "abbrev": view.league.abbrev}
    return reverse("tournament:league_detail", kwargs=kwargs)


class _SoccerLeagueMixin:
    """Stage CRUD here is soccer-only; Rescue stages are provisioned and edited by ``rescue``."""

    @cached_property
    def league(self):
        league = super().league
        if league.league_type != League.Type.SOCCER:
            raise Http404
        return league


class _SoccerStageMixin:
    @cached_property
    def stage(self):
        stage = super().stage
        if stage.league_app != "soccer":
            raise Http404
        return stage


class _StageFormMixin(FormPageMixin):
    form_class = StageForm
    template_name = "stage/form.html"

    def get_success_url(self):
        return _league_url(self)


class StageCreateView(
    HostRequiredMixin,
    _SoccerLeagueMixin,
    LeagueScopedMixin,
    _StageOrderMixin,
    AppendOrderMixin,
    _StageFormMixin,
    CreateView,
):
    submit_label = "Create"

    def get_form_title(self):
        return f"New stage in {self.league.abbrev}"

    def form_valid(self, form):
        form.instance.league = self.league
        form.instance.league_app = "soccer"
        return super().form_valid(form)


class _NextStageMixin:
    """Placed after ``AppendOrderMixin`` so ``form_valid`` runs under the league lock.

    Re-checks the source there: a stale URL or double submit would otherwise append a
    second stage whose seed source is no longer adjacent, which Advance rejects.
    """

    def form_valid(self, form):
        source = get_object_or_404(
            Stage.objects.select_for_update(), pk=self.stage.pk, league=self.league
        )
        last_pk = self.league.stages.order_by("order").values_list("pk", flat=True).last()
        if last_pk != source.pk:
            problem = "it is no longer the last stage of the league"
        elif not next_stage_ready(_fixture_summaries(self.league, [source]).get(source.pk)):
            problem = "it has no reported matches or still has matches scheduled"
        else:
            problem = None
        if problem:
            messages.error(
                self.request, f"Cannot generate a next stage from {source.name}: {problem}."
            )
            return redirect(_league_url(self))

        response = super().form_valid(form)
        if self.object.stage_type == STAGE_TYPE_SINGLE_ELIM:
            SoccerStageConfig.objects.filter(stage=self.object).update(seed_source_stage=source)
        else:
            messages.info(
                self.request,
                f"Created draft stage {self.object.name}. Only single-elimination stages "
                "can be seeded automatically; seed and generate its fixtures manually.",
            )
        return response


class StageCreateNextView(
    HostRequiredMixin,
    _SoccerStageMixin,
    StageScopedMixin,
    _StageOrderMixin,
    AppendOrderMixin,
    _NextStageMixin,
    _StageFormMixin,
    CreateView,
):
    """Create the stage after ``self.stage`` (the source), defaulting to a 4-team bracket."""

    submit_label = "Create & advance"

    def get_initial(self):
        return {
            **super().get_initial(),
            "name": "Finals",
            "stage_type": STAGE_TYPE_SINGLE_ELIM,
            "se_bracket_size": 4,
        }

    def get_form_title(self):
        return f"Next stage after {self.stage.name}"

    def get_context_data(self, **kwargs):
        return super().get_context_data(source_stage=self.stage, **kwargs)

    def get_cancel_url(self):
        return _league_url(self)

    def get_success_url(self):
        if self.object.stage_type == STAGE_TYPE_SINGLE_ELIM:
            return self.url("soccer:advance_preview", pk=self.object.pk)
        return _league_url(self)

    def form_valid(self, form):
        form.instance.league = self.league
        form.instance.league_app = "soccer"
        return super().form_valid(form)


class StageUpdateView(
    HostRequiredMixin, _SoccerStageMixin, StageScopedMixin, _StageFormMixin, UpdateView
):
    def get_object(self, queryset=None):
        return self.stage

    def get_form_title(self):
        return f"Edit stage: {self.object.name}"


class StageDeleteView(HostRequiredMixin, _SoccerStageMixin, StageScopedMixin, ConfirmDeleteView):
    submit_label = "Delete stage"
    protected_message = (
        "This stage cannot be deleted because another stage's seed source points at it. "
        "Reassign or delete the dependent stage first."
    )

    def get_object(self, queryset=None):
        return self.stage

    def get_confirm_heading(self):
        return f"Delete stage: {self.object.name}"

    def get_confirm_warning(self):
        warning = (
            "Only draft stages with no entered teams can be deleted. If the stage has any "
            "entries or is already open/complete, the delete is refused to protect "
            "tournament history."
        )
        if hasattr(self.object, "soccer_config"):
            warning += " Deleting this stage also removes its soccer configuration."
        return warning

    def check_deletable(self):
        # Runs under the stage row lock, so an entry cannot be added between
        # this check and the cascade.
        stage = self.object
        if stage.status != Stage.Status.DRAFT:
            return (
                f"This stage is {stage.get_status_display().lower()}, not draft. Stages that "
                "have been opened or completed cannot be deleted; archive the tournament "
                "instead."
            )
        entry_count = stage.entries.count()
        if entry_count:
            return (
                f"This stage has {entry_count} entered team(s). "
                "Remove entries first before deleting the stage."
            )
        return None

    def get_success_url(self):
        return _league_url(self)


class StageReorderView(HostRequiredMixin, LeagueScopedMixin, _StageOrderMixin, ReorderMixin, View):
    pass


def create_suggested_stages(league, suggestion) -> list[Stage]:
    """Stages ``1..N`` with their configs; each later stage is seeded from the one before."""
    stages = []
    for order, spec in enumerate(suggestion.stages, start=1):
        stage = Stage.objects.create(
            league=league,
            name=spec.name,
            order=order,
            league_app=SOCCER_LEAGUE_APP,
            stage_type=spec.stage_type,
        )
        SoccerStageConfig.objects.create(
            stage=stage,
            rr_legs=spec.rr_legs,
            swiss_rounds=spec.swiss_rounds,
            se_bracket_size=spec.se_bracket_size,
            num_qualifiers=spec.num_qualifiers,
            seed_source_stage=stages[-1] if stages else None,
        )
        stages.append(stage)
    return stages


class StageApplySuggestionView(HostRequiredMixin, _SoccerLeagueMixin, LeagueScopedMixin, View):
    """POST ``key``: create that suggested format's stages, for a league with none yet.

    Suggestions are recomputed here, so a key rendered before the teams or fields
    changed no longer matches and is refused rather than applied stale.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            # Serialises with stage create / reorder, which lock the league too.
            League.objects.select_for_update().filter(pk=self.league.pk).get()
            if self.league.stages.exists():
                messages.error(
                    request,
                    "This league already has stages; suggested formats only apply to a "
                    "league without any.",
                )
                return redirect(_league_url(self))
            key = request.POST.get("key", "")
            inputs = format_suggestion_inputs(self.league)
            suggestion = next((s for s in suggest_formats(**inputs) if s.key == key), None)
            if suggestion is None:
                messages.error(
                    request,
                    "That format is no longer suggested for this league (its teams or "
                    "fields changed). Pick one of the current suggestions.",
                )
                return redirect(_league_url(self))
            stages = create_suggested_stages(self.league, suggestion)
        messages.success(request, _applied_message(stages[0], suggestion))
        return redirect(_league_url(self))


def _applied_message(first, suggestion) -> str:
    names = " → ".join(spec.name for spec in suggestion.stages)
    next_step = f"Next: add the teams to {first.name}"
    groups = suggestion.stages[0].group_sizes
    if groups:
        next_step += f" and give each one a group number from 1 to {len(groups)}"
    return f"Created {names}. {next_step}, then generate its fixtures."
