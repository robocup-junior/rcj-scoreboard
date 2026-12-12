"""Stage create / edit / delete / reorder views (``league.configure``)."""

from functools import cached_property
from types import SimpleNamespace

from auditlog.models import LogEntry
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic.edit import CreateView, UpdateView

from core.activity.audit import created_changes, log_bulk
from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.forms.stage import StageForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    SoccerStageMixin,
    StageScopedMixin,
    archived_response,
)
from core.models import League, Stage, StageEntry
from core.roles import Cap
from core.stage_summary import fixture_summaries, next_stage_ready
from core.views.league import format_suggestion_inputs
from core.views.ordering import AppendOrderMixin, ReorderMixin
from core.web.crud import ConfirmDeleteView, FormPageMixin
from core.web.nav import NextUrlMixin
from soccer.fixtures.swiss import discard_unpaired_rounds
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, SoccerStageConfig
from soccer.results import standings
from soccer.services import AutoSeedError, auto_seed_from_source, candidate_rows
from soccer.stages import series
from soccer.stages.format_suggestions import suggest_formats
from soccer.stages.intake import capacity as intake_capacity
from soccer.stages.intake import places_label
from soccer.stages.plan import create_stage_plan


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


def _league_ends_with_a_final(league) -> bool:
    last = league.stages.select_related("soccer_config").order_by("order").last()
    return last is not None and series.config_plays_final(getattr(last, "soccer_config", None))


class _StageFormMixin(FormPageMixin):
    form_class = StageForm
    template_name = "stage/form.html"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "league": self.league}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = context["form"]
        context["feeds"] = [
            {
                "name": stage.name,
                "places": places_label(getattr(stage, "soccer_config", None)),
                "url": reverse(
                    "tournament:stage_edit",
                    kwargs={
                        "slug": self.tournament.slug,
                        "abbrev": self.league.abbrev,
                        "pk": stage.pk,
                    },
                ),
            }
            for stage in getattr(form, "feeds", [])
        ]
        context["feed_cut"] = getattr(form, "cut", None)
        return context

    def get_success_url(self):
        return _league_url(self)


class _DefaultEntriesMixin:
    """Fill a new stage from its default source (#374).

    The first stage takes every league team. A later stage takes the teams that advanced
    from the previous stage, of any type (Swiss to Swiss included), seeded by its ranking:
    the previous stage becomes its seed source, and the stage is filled once that source is
    complete. Until then, or when the cut needs a decision, it stays empty and the Fixtures
    page says why and offers Reset to source.

    Placed after ``AppendOrderMixin`` so this runs under the league lock: no other stage can
    appear meanwhile. ``bulk_create`` skips auditlog, so each entry is logged by hand.
    """

    def fills_from_source(self, summary) -> bool:
        return next_stage_ready(summary)

    def _source_stage(self, form):
        """The stage the host chose under "Teams come from"; none means "by hand".

        Only a form that did not carry the field (an older tab, the next-stage shortcut)
        falls back to the league's last stage (#374).
        """
        if form._posted("seed_source_stage"):
            return form.cleaned_data.get("seed_source_stage")
        return self.league.stages.order_by("order").last()

    def form_valid(self, form):
        previous = self._source_stage(form)
        if previous is None:
            return self._enter_league_teams(form)
        summary = fixture_summaries([previous], with_changes=False).get(previous.pk)
        fill = self.fills_from_source(summary)
        stage_type = form.cleaned_data["stage_type"]
        if fill:
            candidates = candidate_rows(stage_type, previous, standings.compute(previous))
        else:
            # Filled later: the source's teams are the most it can pass on, so a Swiss round
            # count is still checked now, at creation.
            candidates = range(previous.entries.filter(status=StageEntry.Status.ACTIVE).count())
        first, last = form.derived_places() or (1, None)
        wanted = SimpleNamespace(takes_from_place=first, takes_to_place=last)
        capacity = intake_capacity(
            stage_type, form.cleaned_data.get("se_bracket_size"), wanted, candidates
        )
        enough = len(candidates) >= first - 1 + capacity
        if capacity and enough and not form.check_entry_count(capacity):
            return self.form_invalid(form)
        response = super().form_valid(form)
        stage = self.object
        # Through save(), not update(): auditlog logs the seed source.
        for config in SoccerStageConfig.objects.filter(stage=stage):
            config.seed_source_stage = previous
            config.save(update_fields=["seed_source_stage"])
        self._fill(stage, previous, fill)
        return response

    def _fill(self, stage, source, fill):
        if not fill:
            messages.info(
                self.request,
                f"{stage.name} will take its teams from {source.name} once {source.name} is "
                "complete. Advance fills the list.",
            )
            return
        try:
            result = auto_seed_from_source(stage, actor=self.request.user)
        except AutoSeedError:
            messages.info(
                self.request,
                f"{stage.name} could not be filled from {source.name} automatically. "
                "Review the teams on Fixtures, then use the button there to fill them.",
            )
            return
        n = len(result.entries)
        messages.success(
            self.request,
            f"Entered {n} team{'s' if n != 1 else ''} from {source.name} into {stage.name}, "
            "seeded by their ranking.",
        )

    def _enter_league_teams(self, form):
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
    _DefaultEntriesMixin,
    _StageFormMixin,
    CreateView,
):
    required_caps = Cap.LEAGUE_CONFIGURE
    submit_label = "Create"

    def get_initial(self):
        initial = {**super().get_initial(), "third_place_match": True}
        if _league_ends_with_a_final(self.league):
            # Nothing is suggested after a stage that plays the final (H-N56 a).
            initial.update(stage_type="", name="")
        return initial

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
    Fills the new stage like ``_DefaultEntriesMixin``, but always tries: the host asked for it.

    Re-checks the source there: a stale URL or double submit would otherwise append a
    second stage whose seed source is no longer adjacent, which Advance rejects.
    """

    def fills_from_source(self, summary) -> bool:
        return True

    def form_valid(self, form):
        source = get_object_or_404(
            Stage.objects.select_for_update(), pk=self.stage.pk, league=self.league
        )
        last_pk = self.league.stages.order_by("order").values_list("pk", flat=True).last()
        if last_pk != source.pk:
            problem = "it is no longer the last stage of the league"
        else:
            summary = fixture_summaries([source], with_changes=False).get(source.pk)
            problem = _next_stage_problem(summary)
        if problem:
            messages.error(
                self.request, f"Cannot generate a next stage from {source.name}: {problem}."
            )
            return redirect(_league_url(self))

        return super().form_valid(form)


class StageCreateNextView(
    CapabilityRequiredMixin,
    SoccerStageMixin,
    StageScopedMixin,
    _StageOrderMixin,
    AppendOrderMixin,
    _NextStageMixin,
    _DefaultEntriesMixin,
    _StageFormMixin,
    CreateView,
):
    """Create the stage after ``self.stage`` (the source), defaulting to a 4-team bracket, or
    after a Swiss or a round robin to the knockout ``series.finals_for`` its teams."""

    required_caps = Cap.LEAGUE_CONFIGURE
    submit_label = "Create & advance"

    def get_initial(self):
        if series.config_plays_final(getattr(self.stage, "soccer_config", None)):
            # The source plays the final: nothing is suggested after it (H-N56 a).
            return {
                **super().get_initial(),
                "name": "",
                "stage_type": "",
                "seed_source_stage": self.stage.pk,
                "third_place_match": True,
            }
        size, third = 4, True
        if series.finals_after(self.stage):
            teams = self.stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
            size, third = series.finals_for(teams or self.league.teams.count())
        return {
            **super().get_initial(),
            "name": "Finals",
            "stage_type": STAGE_TYPE_SINGLE_ELIM,
            "seed_source_stage": self.stage.pk,
            "se_bracket_size": size,
            "third_place_match": third,
        }

    def get_form_title(self):
        return f"Next stage after {self.stage.name}"

    def get_context_data(self, **kwargs):
        summary = fixture_summaries([self.stage]).get(self.stage.pk)
        early_exit = None
        if summary is not None and summary.can_end_early:
            first, last = summary.current_round + 1, summary.round_count
            early_exit = f"Round {first}" if first == last else f"Rounds {first}\u2013{last}"
        return super().get_context_data(source_stage=self.stage, early_exit=early_exit, **kwargs)

    def get_cancel_url(self):
        return _league_url(self)

    def get_success_url(self):
        return self.url("soccer:advance_preview", pk=self.object.pk)

    def form_valid(self, form):
        form.instance.league = self.league
        form.instance.league_app = "soccer"
        return super().form_valid(form)


class StageUpdateView(
    TournamentLockedPostMixin,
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

    def form_valid(self, form):
        response = super().form_valid(form)
        self._drop_surplus_swiss_rounds()
        return response

    def _drop_surplus_swiss_rounds(self):
        """Lowering ``swiss_rounds`` removes the planned rounds above it, one log entry each.

        Runs under the tournament lock the POST holds, so pairing cannot run meanwhile.
        """
        # Re-read: the form saved the config through update_or_create.
        cap = (
            SoccerStageConfig.objects.filter(stage=self.object)
            .values_list("swiss_rounds", flat=True)
            .first()
        )
        if self.object.stage_type != STAGE_TYPE_SWISS or cap is None:
            return
        if deleted := discard_unpaired_rounds(self.object, above=cap):
            messages.warning(
                self.request,
                f"{deleted} planned match{'es' if deleted != 1 else ''} in rounds beyond "
                f"{cap} {'were' if deleted != 1 else 'was'} deleted.",
            )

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
            "Only stages with no entered teams and no played matches can be deleted. "
            "Otherwise the delete is refused to protect tournament history."
        )
        if hasattr(self.object, "soccer_config"):
            warning += " Deleting this stage also removes its soccer configuration."
        return warning

    def check_deletable(self):
        # Runs under the stage row lock, so an entry cannot be added between
        # this check and the cascade.
        stage = self.object
        # No stored status for Soccer (2026-11-03): "has been played" is read from the matches.
        played = stage.matches.filter(
            status__in=["completed", "forfeited", "withdrawn_forfeit"], is_bye=False
        ).count()
        if played:
            return (
                f"This stage has {played} played match(es). Stages with results cannot be "
                "deleted; archive the tournament instead."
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
    return create_stage_plan(league, suggestion.stages)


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
            entries = StageEntry.objects.bulk_create(
                StageEntry(stage=stages[0], team=team) for team in self.league.teams.all()
            )
            log_bulk(
                entries,
                action=LogEntry.Action.CREATE,
                actor=request.user,
                changes_for=created_changes,
            )
        messages.success(request, _applied_message(stages[0], suggestion, len(entries)))
        return redirect(_league_url(self))


def _applied_message(first, suggestion, teams: int) -> str:
    names = " → ".join(spec.name for spec in suggestion.stages)
    entered = f"Entered {teams} team{'s' if teams != 1 else ''} in {first.name}"
    groups = suggestion.stages[0].group_sizes
    if groups:
        entered += f"; give each one a group number from 1 to {len(groups)}"
    return f"Created {names}. {entered}, then generate its fixtures."
