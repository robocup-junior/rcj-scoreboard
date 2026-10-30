"""Stage create / edit / delete / reorder views (``league.configure``)."""

from functools import cached_property

from auditlog.models import LogEntry
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic.edit import CreateView, UpdateView

from core.archive import TournamentArchived, lock_tournament
from core.audit import created_changes, log_bulk
from core.crud import ConfirmDeleteView, FormPageMixin
from core.forms.tournament import StageForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    SoccerStageMixin,
    StageScopedMixin,
    archived_response,
)
from core.models import League, Stage, StageEntry
from core.nav import NextUrlMixin
from core.roles import Cap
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


class _StageFormMixin(FormPageMixin):
    form_class = StageForm
    template_name = "stage/form.html"

    def get_success_url(self):
        return _league_url(self)


class _FirstStageEntriesMixin:
    """Enter every league team into the league's first stage.

    Placed after ``AppendOrderMixin`` so the "first stage" check runs under the
    league lock. Later stages start empty: seeded from the previous stage or
    entered by hand. ``bulk_create`` skips auditlog, so each entry is logged by hand,
    as ``StageEntryBulkCopyView`` does.
    """

    def form_valid(self, form):
        # Runs under the league lock, so no other stage can appear meanwhile.
        if self.league.stages.exists():
            return super().form_valid(form)
        # Lock the roster so the Swiss check and the entries use the same teams.
        # of=("self",): Team's default ordering joins League/Tournament, which
        # must not be row-locked here (Tournament delete locks them first).
        teams = list(self.league.teams.select_for_update(of=("self",)))
        if not form.check_entry_count(len(teams)):
            return self.form_invalid(form)
        response = super().form_valid(form)
        stage = self.object
        entries = StageEntry.objects.bulk_create(
            StageEntry(stage=stage, team=team) for team in teams
        )
        log_bulk(
            entries,
            action=LogEntry.Action.CREATE,
            actor=self.request.user,
            changes_for=created_changes,
        )
        if teams:
            n = len(teams)
            messages.success(
                self.request,
                f"Entered all {n} team{'s' if n != 1 else ''} from "
                f"{self.league.abbrev} into {stage.name}.",
            )
        return response


class StageCreateView(
    CapabilityRequiredMixin,
    _SoccerLeagueMixin,
    LeagueScopedMixin,
    _StageOrderMixin,
    AppendOrderMixin,
    _FirstStageEntriesMixin,
    _StageFormMixin,
    CreateView,
):
    required_caps = Cap.LEAGUE_CONFIGURE
    submit_label = "Create"

    def get_initial(self):
        return {
            **super().get_initial(),
            "third_place_match": self.tournament.has_third_place_match,
        }

    def get_form_title(self):
        return f"New stage in {self.league.abbrev}"

    def form_valid(self, form):
        form.instance.league = self.league
        form.instance.league_app = "soccer"
        return super().form_valid(form)


def _next_stage_problem(summary) -> str | None:
    """Why a last stage cannot seed a next one, naming only the cause that applies."""
    if next_stage_ready(summary) or (summary is not None and summary.can_end_early):
        return None
    if summary is None:
        return "it has no matches yet"
    if summary.outstanding_count:
        problem = f"it still has {summary.outstanding_count} match(es) scheduled"
        if summary.rounds_left:
            problem += (
                ". Once none are scheduled, use Generate next stage now under More, "
                "or lower the Swiss rounds in Edit"
            )
        return problem
    if not summary.reported_count:
        return "it has no reported matches (all were cancelled)"
    return "its Swiss round count is missing; set it in Edit"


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
        else:
            summary = _fixture_summaries(self.league, [source]).get(source.pk)
            problem = _next_stage_problem(summary)
        if problem:
            messages.error(
                self.request, f"Cannot generate a next stage from {source.name}: {problem}."
            )
            return redirect(_league_url(self))

        response = super().form_valid(form)
        if self.object.stage_type == STAGE_TYPE_SINGLE_ELIM:
            # Through save(), not update(): auditlog logs the seed source.
            for config in SoccerStageConfig.objects.filter(stage=self.object):
                config.seed_source_stage = source
                config.save(update_fields=["seed_source_stage"])
        else:
            messages.info(
                self.request,
                f"Created draft stage {self.object.name}. Only single-elimination stages "
                "can be seeded automatically; seed and generate its fixtures manually.",
            )
        return response


class StageCreateNextView(
    CapabilityRequiredMixin,
    SoccerStageMixin,
    StageScopedMixin,
    _StageOrderMixin,
    AppendOrderMixin,
    _NextStageMixin,
    _StageFormMixin,
    CreateView,
):
    """Create the stage after ``self.stage`` (the source), defaulting to a 4-team bracket."""

    required_caps = Cap.LEAGUE_CONFIGURE
    submit_label = "Create & advance"

    def get_initial(self):
        return {
            **super().get_initial(),
            "name": "Finals",
            "stage_type": STAGE_TYPE_SINGLE_ELIM,
            "se_bracket_size": 4,
            "third_place_match": self.tournament.has_third_place_match,
        }

    def get_form_title(self):
        return f"Next stage after {self.stage.name}"

    def get_context_data(self, **kwargs):
        summary = _fixture_summaries(self.league, [self.stage]).get(self.stage.pk)
        early_exit = None
        if summary is not None and summary.can_end_early:
            first, last = summary.current_round + 1, summary.round_count
            early_exit = f"Round {first}" if first == last else f"Rounds {first}\u2013{last}"
        return super().get_context_data(source_stage=self.stage, early_exit=early_exit, **kwargs)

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
    CapabilityRequiredMixin,
    SoccerStageMixin,
    StageScopedMixin,
    NextUrlMixin,
    _StageFormMixin,
    UpdateView,
):
    """Honours ``next`` so a precondition's "Edit stage settings" link returns to its page."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get_object(self, queryset=None):
        return self.stage

    def get_form_title(self):
        return f"Edit stage: {self.object.name}"

    def get_success_url(self):
        return self.get_next_url() or super().get_success_url()


class StageDeleteView(
    CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, ConfirmDeleteView
):
    required_caps = Cap.LEAGUE_CONFIGURE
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


class StageReorderView(
    CapabilityRequiredMixin, LeagueScopedMixin, _StageOrderMixin, ReorderMixin, View
):
    required_caps = Cap.LEAGUE_CONFIGURE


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


class StageApplySuggestionView(
    CapabilityRequiredMixin, _SoccerLeagueMixin, LeagueScopedMixin, View
):
    """POST ``key``: create that suggested format's stages, for a league with none yet.

    Suggestions are recomputed here, so a key rendered before the teams or fields
    changed no longer matches and is refused rather than applied stale.
    """

    required_caps = Cap.LEAGUE_CONFIGURE
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            # Serialises with stage create / reorder, which lock the league too.
            try:
                lock_tournament(self.tournament.pk)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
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
