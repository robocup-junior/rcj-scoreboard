"""Stage edit / delete / reorder views and suggested formats (``league.configure``).

New soccer stages are made on the Stages step (``core.views.stage_series``)."""

from functools import cached_property

from auditlog.models import LogEntry
from django.contrib import messages
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views import View
from django.views.generic.edit import UpdateView

from core.activity.audit import created_changes, log_bulk
from core.archive import lock_tournament
from core.forms.stage import StageForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    SoccerStageMixin,
    StageScopedMixin,
    TournamentLockedPostMixin,
)
from core.models import League, Stage, StageEntry
from core.roles import Cap
from core.views.league import format_suggestion_inputs
from core.views.ordering import ReorderMixin
from core.web.crud import ConfirmDeleteView, FormPageMixin
from core.web.nav import NextUrlMixin
from soccer.fixtures.swiss import discard_unpaired_rounds
from soccer.models import STAGE_TYPE_SWISS, SoccerStageConfig
from soccer.stages.format_suggestions import suggest_formats
from soccer.stages.intake import places_label
from soccer.stages.plan import create_stage_plan


class _StageOrderMixin:
    def order_parent(self):
        return self.league

    def order_siblings(self):
        return self.league.stages.all()

    def reorder_refusal(self, moved):
        """A stage with matches keeps its place: their codes (``IR#2:07``) carry it (#710).

        Moving it would leave its codes on the old position, and a stage moved into that
        position would hand out the same codes again.
        """
        fixed = list(
            Stage.objects.filter(pk__in=[s.pk for s in moved], matches__isnull=False)
            .distinct()
            .order_by("order")
            .values_list("name", flat=True)
        )
        if not fixed:
            return None
        messages.error(
            self.request,
            _(
                "A stage with matches keeps its place, because match codes contain the stage's "
                "position (%(code)s is match 7 of stage 2). To move it, unlock its team list "
                "first, which deletes its matches. Not moved: %(stages)s."
            )
            % {"code": f"{self.league.abbrev}#2:07", "stages": ", ".join(fixed)},
        )
        return JsonResponse({"error": "stage_has_matches", "detail": {"stages": fixed}}, status=400)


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
        return _("Edit stage: %(name)s") % {"name": self.object.name}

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
                ngettext(
                    "%(count)s planned match in rounds beyond %(last)s was deleted.",
                    "%(count)s planned matches in rounds beyond %(last)s were deleted.",
                    deleted,
                )
                % {"count": deleted, "last": cap},
            )

    def get_success_url(self):
        return self.get_next_url() or super().get_success_url()


class StageDeleteView(
    CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, ConfirmDeleteView
):
    required_caps = Cap.LEAGUE_CONFIGURE
    submit_label = gettext_lazy("Delete stage")
    protected_message = gettext_lazy(
        "This stage cannot be deleted because another stage's seed source points at it. "
        "Reassign or delete the dependent stage first."
    )

    def get_object(self, queryset=None):
        return self.stage

    def get_confirm_heading(self):
        return _("Delete stage: %(name)s") % {"name": self.object.name}

    def get_confirm_warning(self):
        warning = _(
            "Only stages with no entered teams and no played matches can be deleted. "
            "Otherwise the delete is refused to protect tournament history."
        )
        if hasattr(self.object, "soccer_config"):
            warning += " " + _("Deleting this stage also removes its soccer configuration.")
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
            return _(
                "This stage has %(count)s played match(es). Stages with results cannot be "
                "deleted; archive the tournament instead."
            ) % {"count": played}
        entry_count = stage.entries.count()
        if entry_count:
            return _(
                "This stage has %(count)s entered team(s). "
                "Remove entries first before deleting the stage."
            ) % {"count": entry_count}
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
            lock_tournament(self.tournament.pk)
            League.objects.select_for_update().filter(pk=self.league.pk).get()
            if self.league.stages.exists():
                messages.error(
                    request,
                    _(
                        "This league already has stages; suggested formats only apply to a "
                        "league without any."
                    ),
                )
                return redirect(_league_url(self))
            key = request.POST.get("key", "")
            inputs = format_suggestion_inputs(self.league)
            suggestion = next((s for s in suggest_formats(**inputs) if s.key == key), None)
            if suggestion is None:
                messages.error(
                    request,
                    _(
                        "That format is no longer suggested for this league (its teams or "
                        "fields changed). Pick one of the current suggestions."
                    ),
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
    groups = suggestion.stages[0].group_sizes
    if groups:
        text = ngettext(
            "Created %(stages)s. Entered %(count)s team in %(stage)s; give each one a group number "
            "from 1 to %(groups)s, then generate its fixtures.",
            "Created %(stages)s. Entered %(count)s teams in %(stage)s; give each one a group number "
            "from 1 to %(groups)s, then generate its fixtures.",
            teams,
        )
    else:
        text = ngettext(
            "Created %(stages)s. Entered %(count)s team in %(stage)s, then generate its fixtures.",
            "Created %(stages)s. Entered %(count)s teams in %(stage)s, then generate its fixtures.",
            teams,
        )
    return text % {
        "stages": names,
        "count": teams,
        "stage": first.name,
        "groups": len(groups or ()),
    }
