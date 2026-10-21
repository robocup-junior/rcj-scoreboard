"""Scoreboard-native Rescue HTML views."""

import copy
import csv
import io
import json
import zoneinfo
from datetime import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, ProtectedError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import TemplateView, View
from django.views.generic.edit import CreateView

from core.crud import FailedSaveStatusMixin
from core.mixins import (
    CapabilityRequiredMixin,
    HostRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    StageScopedMixin,
    role_denied_message,
)
from core.models import League, Stage
from core.roles import Cap, Sport
from core.scopes import can_edit_tournament, tournaments_editable_by
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LABELS,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.forms import (
    RescueCsvImportForm,
    RescueFieldForm,
    RescueMapCreateForm,
    RescueMapEditorForm,
    RescueMapImportForm,
    RescueMazeMapEditorForm,
    RescueMazeMapImportForm,
    RescueRankingConfigForm,
    RescueRoundForm,
    RescueRunForm,
    RescueScheduleGeneratorForm,
    RescueStageForm,
    normalize_line_map_definition,
    normalize_maze_map_definition,
)
from rescue.map_render import compose_scoresheet_page, render_line_map_png, render_maze_map_png
from rescue.models import (
    MAP_STAGE_TYPES,
    RUN_STAGE_TYPES,
    RescueField,
    RescueMap,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)
from rescue.ranking import compute_ranking
from rescue.run_writes import lock_run, run_version
from rescue.schedule_generator import generate_schedule

_SESSION_PREVIEW_KEY = "rescue_schedule_preview"


def _tournament_tz(tournament):
    """The tournament's configured timezone, falling back to UTC for a
    corrupted/invalid value -- mirrors soccer.views' fallback."""
    try:
        return zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError:
        return zoneinfo.ZoneInfo("UTC")


def _require_rescue_league(league):
    if league.league_type != League.Type.RESCUE:
        raise Http404
    return league


def _require_rescue_stage(stage):
    if stage.league_app != RESCUE_APP_LABEL:
        raise Http404
    return stage


def _is_run_stage(stage):
    return stage.stage_type in RUN_STAGE_TYPES


def _require_run_stage(stage):
    if not _is_run_stage(stage):
        raise Http404
    return stage


def _is_map_stage(stage):
    return stage.stage_type in MAP_STAGE_TYPES


def _require_map_stage(stage):
    if not _is_map_stage(stage):
        raise Http404
    return stage


def _is_maze_stage(stage):
    return stage.stage_type == RESCUE_STAGE_TYPE_MAZE


def _is_technical_challenge_stage(stage):
    return stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE


class RescueTournamentLandingView(PublicOrMemberMixin, TemplateView):
    """Tournament-level Rescue entry point: the "Common" (Teams / Rounds /
    Fields) + "Leagues" card-grid dashboard from the CMS migration plan,
    Phase 3a-A."""

    template_name = "rescue/landing.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = list(
            self.tournament.leagues.filter(league_type=League.Type.RESCUE)
            .order_by("order", "name")
            .prefetch_related("stages")
        )
        if self.staff.scoped:
            # Role holders see only the leagues their roles work in.
            leagues = [league for league in leagues if self.staff.works_in(league)]
        for league in leagues:
            league.rescue_can_configure = Cap.LEAGUE_CONFIGURE in self.staff.caps(league)
            league.rescue_stage_cards = self._stage_cards(league)
        ctx.update(
            {
                "tournament": self.tournament,
                "leagues": leagues,
                "can_edit": can_edit_tournament(self.request.user, self.tournament),
            }
        )
        return ctx

    def _stage_cards(self, league):
        """One card row per Rescue stage: run-stages get a Runs pill (plus a
        Maps pill when the stage type actually owns maps -- Simulation is a
        run stage with no map concept, see ``MAP_STAGE_TYPES``), other stage
        types get a single Open pill."""
        staff_caps = self.staff.caps(league)
        caps = {
            "can_configure": Cap.LEAGUE_CONFIGURE in staff_caps,
            "can_view_maps": Cap.RESCUE_MAPS_VIEW_READY in staff_caps,
            "can_view_schedule": Cap.SCHEDULE_VIEW in staff_caps,
            "can_score": Cap.RESULTS_ENTER in staff_caps,
        }
        cards = []
        for stage in league.stages.filter(league_app=RESCUE_APP_LABEL).order_by("order", "name"):
            cards.append(
                {
                    "stage": stage,
                    "is_run_stage": _is_run_stage(stage),
                    "has_maps": _is_map_stage(stage),
                    "type_label": RESCUE_STAGE_TYPE_LABELS.get(stage.stage_type, stage.stage_type),
                    "caps": caps,
                }
            )
        return cards


class RescueRoundListView(CapabilityRequiredMixin, TemplateView):
    """Tournament-wide Round management (Common -> Rounds card target)."""

    required_caps = {"GET": Cap.RESCUE_FIELDS_VIEW, "POST": Cap.LEAGUE_CONFIGURE}
    capability_sport = Sport.RESCUE
    tournament_wide_caps = frozenset({Cap.LEAGUE_CONFIGURE})  # rounds serve every league

    template_name = "rescue/rounds.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["rounds"] = RescueRound.objects.filter(tournament=self.tournament).order_by("name")
        ctx["form"] = kwargs.get("form") or RescueRoundForm(tournament=self.tournament)
        return ctx

    def post(self, request, *args, **kwargs):
        form = RescueRoundForm(request.POST, tournament=self.tournament)
        if form.is_valid():
            form.save()
            messages.success(request, "Round added.")
            return redirect("rescue:rounds", slug=self.tournament.slug)
        return self.render_to_response(self.get_context_data(form=form), status=400)


class RescueRoundDeleteView(CapabilityRequiredMixin, View):
    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE
    tournament_wide_caps = frozenset({Cap.LEAGUE_CONFIGURE})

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

    required_caps = {"GET": Cap.RESCUE_FIELDS_VIEW, "POST": Cap.LEAGUE_CONFIGURE}
    capability_sport = Sport.RESCUE
    tournament_wide_caps = frozenset({Cap.LEAGUE_CONFIGURE})  # fields serve every league

    template_name = "rescue/fields.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["fields"] = RescueField.objects.filter(tournament=self.tournament).order_by("name")
        ctx["form"] = kwargs.get("form") or RescueFieldForm(tournament=self.tournament)
        return ctx

    def post(self, request, *args, **kwargs):
        form = RescueFieldForm(request.POST, tournament=self.tournament)
        if form.is_valid():
            form.save()
            messages.success(request, "Field added.")
            return redirect("rescue:fields", slug=self.tournament.slug)
        return self.render_to_response(self.get_context_data(form=form), status=400)


class RescueFieldDeleteView(CapabilityRequiredMixin, View):
    required_caps = Cap.LEAGUE_CONFIGURE
    capability_sport = Sport.RESCUE
    tournament_wide_caps = frozenset({Cap.LEAGUE_CONFIGURE})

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
                "can_edit": can_edit_tournament(self.request.user, self.tournament),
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
                maps = stage.rescue_maps.all()
                # Match the maps list: drafts are hidden from those who cannot see them.
                if Cap.RESCUE_MAPS_VIEW_DRAFTS not in self.staff.caps(league):
                    maps = maps.filter(is_finished=True)
                ctx["map_count"] = maps.count()
        elif is_technical_challenge_stage:
            ctx["technical_challenge_team_count"] = league.teams.count()
        config = getattr(stage, "rescue_ranking_config", None)
        ctx["ranking_disclosed"] = bool(config and config.disclose)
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


# ---------------------------------------------------------------------------
# Maps
# ---------------------------------------------------------------------------


LOCKED_MAP_RUN_STATUSES = (
    RescueRun.Status.RUNNING,
    RescueRun.Status.SCORED,
    RescueRun.Status.SIGNED,
)

#: A run in one of these statuses has been played and carries a result
#: (the same set the ranking counts), so the run overview's bulk delete
#: skips it.
PLAYED_RUN_STATUSES = LOCKED_MAP_RUN_STATUSES


def _map_has_locked_runs(map_):
    return map_.runs.filter(status__in=LOCKED_MAP_RUN_STATUSES).exists()


def _unique_map_name(stage, base_name, exclude_pk=None):
    def _taken(candidate):
        qs = RescueMap.objects.filter(stage=stage, name=candidate)
        if exclude_pk is not None:
            qs = qs.exclude(pk=exclude_pk)
        return qs.exists()

    candidate = base_name
    suffix = 2
    while _taken(candidate):
        candidate = f"{base_name} {suffix}"
        suffix += 1
    return candidate


def _eligible_save_as_stages(user, rescue_type):
    """Stages that may receive a "Save As" copy.

    The caller must have edit rights on the owning tournament
    (``scopes.tournaments_editable_by``), the stage must be a Rescue
    run-stage of the *same* rescue_type as the source map (a Line map may
    only land on a Line stage), and the stage must not have started
    running yet -- ``_map_has_locked_runs`` applied stage-wide instead of
    map-specific, since Save As always creates a brand new map row.

    Source: rcj-rescue-cms-1's line_2026.pug:94 / maze_2026.pug:94
    ``b_competitions`` select. The CMS picks a target *competition* and
    keeps the league id fixed; Django's League belongs to exactly one
    Tournament, so the equivalent flat picker here is a target *Stage*.
    """
    return (
        Stage.objects.filter(
            league__tournament__in=tournaments_editable_by(user),
            league_app=RESCUE_APP_LABEL,
            stage_type=rescue_type,
        )
        .exclude(rescue_runs__status__in=LOCKED_MAP_RUN_STATUSES)
        .select_related("league", "league__tournament")
        .order_by("league__tournament__name", "league__tournament_id", "league__abbrev", "order")
    )


class RescueMapListView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    required_caps = {"GET": Cap.RESCUE_MAPS_VIEW_READY, "POST": Cap.RESCUE_MAPS_EDIT}
    template_name = "rescue/maps_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        league = _require_rescue_league(self.league)
        maps = stage.rescue_maps.annotate(run_count=Count("runs")).order_by("name")
        if not self.holds(Cap.RESCUE_MAPS_VIEW_DRAFTS):
            maps = maps.filter(is_finished=True)
        maps = list(maps)
        ctx.update(
            {
                "tournament": self.tournament,
                "league": league,
                "stage": stage,
                "maps": maps,
                "ready_count": sum(map_.is_finished for map_ in maps),
                "create_form": kwargs.get("create_form") or RescueMapCreateForm(stage=stage),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        form = RescueMapCreateForm(request.POST, stage=stage)
        if form.is_valid():
            # Map creation is bound directly to the editor (migration plan
            # Phase 3a-C): minting the row here only exists to redirect
            # straight into the blank editor, never a standalone map form.
            map_ = form.save()
            return redirect(
                "rescue:stage_map_editor",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
                map_pk=map_.pk,
            )
        ctx = self.get_context_data(create_form=form)
        return self.render_to_response(ctx, status=400)


class RescueMapDeleteView(CapabilityRequiredMixin, StageScopedMixin, View):
    required_caps = Cap.RESCUE_MAPS_EDIT

    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        if _map_has_locked_runs(map_):
            messages.error(request, "Maps cannot be deleted after a run has started.")
            return redirect(
                "rescue:stage_maps",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
            )
        try:
            map_.delete()
        except ProtectedError:
            messages.error(request, "Maps used by a run cannot be deleted.")
        else:
            messages.success(request, "Map deleted.")
        return redirect(
            "rescue:stage_maps", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


class RescueMapEditorView(CapabilityRequiredMixin, StageScopedMixin, View):
    """The tile grid editor. ``map_pk`` is optional: absent means editing
    the map just minted by :class:`RescueMapListView`'s create form (there
    is no separate "new map" blank state -- creation always lands here).

    Dispatches to the Line tile-grid editor or the Maze cell/wall editor
    based on ``stage.stage_type`` -- same URLs and model, different form
    class, template, and JSON contract per the migration plan's D4 note."""

    required_caps = {"GET": Cap.RESCUE_MAPS_VIEW_READY, "POST": Cap.RESCUE_MAPS_EDIT}

    def _get_map(self, stage):
        return get_object_or_404(RescueMap, pk=self.kwargs["map_pk"], stage=stage)

    def _form_class(self, stage):
        return RescueMazeMapEditorForm if _is_maze_stage(stage) else RescueMapEditorForm

    def _template_name(self, stage):
        return "rescue/maze_map_editor.html" if _is_maze_stage(stage) else "rescue/map_editor.html"

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = self._get_map(stage)
        if not map_.is_finished and not self.holds(Cap.RESCUE_MAPS_VIEW_DRAFTS):
            raise Http404
        form = self._form_class(stage)(instance=map_)
        return render(request, self._template_name(stage), self._context(stage, map_, form))

    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = self._get_map(stage)
        if _map_has_locked_runs(map_):
            messages.error(request, "Maps cannot be edited after a run has started.")
            return redirect(
                "rescue:stage_map_editor",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
                map_pk=map_.pk,
            )
        form = self._form_class(stage)(request.POST, instance=map_)
        if form.is_valid():
            if request.POST.get("action") == "duplicate":
                duplicate = form.save(commit=False)
                duplicate.pk = None
                duplicate.stage = stage
                duplicate.name = _unique_map_name(stage, f"{duplicate.name} copy")
                duplicate.save()
                messages.success(request, "Map duplicated.")
                return redirect(
                    "rescue:stage_map_editor",
                    slug=self.tournament.slug,
                    abbrev=stage.league.abbrev,
                    pk=stage.pk,
                    map_pk=duplicate.pk,
                )
            form.save()
            messages.success(request, "Map saved.")
            return redirect(
                "rescue:stage_map_editor",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
                map_pk=map_.pk,
            )
        return render(
            request, self._template_name(stage), self._context(stage, map_, form), status=400
        )

    def _context(self, stage, map_, form):
        is_maze = _is_maze_stage(stage)
        normalizer = normalize_maze_map_definition if is_maze else normalize_line_map_definition
        import_form_class = RescueMazeMapImportForm if is_maze else RescueMapImportForm
        can_save_as = can_edit_tournament(self.request.user, self.tournament)
        can_edit = self.holds(Cap.RESCUE_MAPS_EDIT)
        if not can_edit:
            for field in form.fields.values():
                field.disabled = True
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "map": map_,
            "form": form,
            "map_definition": normalizer(map_.definition or {}, instance=map_),
            "import_form": import_form_class(instance=map_),
            "can_save_as": can_save_as,
            "can_edit_map": can_edit,
            "save_as_stages": (
                _eligible_save_as_stages(self.request.user, stage.stage_type)
                if can_save_as
                else Stage.objects.none()
            ),
        }


class RescueMapExportView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Download a map's tile/cell definition as JSON (mirrors the CMS
    editor's "Export JSON" toolbar button)."""

    required_caps = Cap.RESCUE_MAPS_VIEW_READY

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        if not map_.is_finished and not self.holds(Cap.RESCUE_MAPS_VIEW_DRAFTS):
            raise Http404
        common = {
            "name": map_.name,
            "width": map_.width,
            "length": map_.length,
            "height": map_.height,
            "duration": map_.duration_seconds,
            "finished": map_.is_finished,
        }
        if _is_maze_stage(stage):
            payload = normalize_maze_map_definition(map_.definition or {}, instance=map_)
            payload.update(common)
        else:
            payload = normalize_line_map_definition(map_.definition or {}, instance=map_)
            payload.update(common)
            payload["victims"] = {"live": map_.live_victims, "dead": map_.dead_victims}
        response = HttpResponse(json.dumps(payload, indent=2), content_type="application/json")
        response["Content-Disposition"] = f'attachment; filename="{map_.name}.json"'
        return response


class RescueMapImportView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Import a previously exported map JSON into an existing map row
    (mirrors the CMS editor's "Import JSON" toolbar button)."""

    required_caps = Cap.RESCUE_MAPS_EDIT

    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        if _map_has_locked_runs(map_):
            messages.error(request, "Maps cannot be imported after a run has started.")
        else:
            is_maze = _is_maze_stage(stage)
            form_class = RescueMazeMapImportForm if is_maze else RescueMapImportForm
            form = form_class(request.POST, request.FILES, instance=map_)
            if not form.is_valid():
                messages.error(request, "Could not import that file.")
            else:
                data = form.cleaned_data["file"]
                imported_name = data.get("name") or map_.name
                if imported_name != map_.name:
                    unique_name = _unique_map_name(stage, imported_name, exclude_pk=map_.pk)
                    if unique_name != imported_name:
                        messages.info(
                            request,
                            f'A map named "{imported_name}" already exists in this stage; '
                            f'imported as "{unique_name}".',
                        )
                    imported_name = unique_name
                map_.name = imported_name
                map_.width = int(data.get("width") or map_.width)
                map_.length = int(data.get("length") or map_.length)
                map_.height = int(data.get("height") or map_.height)
                map_.duration_seconds = int(data.get("duration") or map_.duration_seconds)
                map_.is_finished = bool(data.get("finished"))
                if not is_maze:
                    map_.live_victims = int(data.get("victims", {}).get("live", map_.live_victims))
                    map_.dead_victims = int(data.get("victims", {}).get("dead", map_.dead_victims))
                map_.definition = data
                try:
                    with transaction.atomic():
                        map_.save()
                except IntegrityError:
                    messages.error(
                        request, f'A map named "{imported_name}" already exists in this stage.'
                    )
                else:
                    messages.success(request, "Map imported.")
        return redirect(
            "rescue:stage_map_editor",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            map_pk=map_.pk,
        )


class RescueMapSaveAsView(HostRequiredMixin, StageScopedMixin, View):
    """ "Save As" toolbar action: deep-copies a map's full JSON definition
    into a brand-new ``RescueMap`` row, optionally in a different
    tournament's stage that the caller also administers.

    Source: rcj-rescue-cms-1's line_2026.pug:60-100 / maze_2026.pug:55-100
    "Save As" modal + line_2026.js:767-820 ``saveMapAs()``. The CMS scopes
    the target picker to one flat "competition" select and keeps the
    league id fixed across the copy; Django's League belongs to exactly
    one Tournament, so the equivalent flat picker here is a target
    *Stage* (see ``_eligible_save_as_stages``).

    Gated by ``HostRequiredMixin`` on the *source* tournament (matches the
    CMS's host-only mapEditor route). The *target* tournament additionally
    needs its own edit-rights check below -- Save As can cross tournament
    boundaries, and a host of tournament A must not be able to drop maps
    into tournament B merely because A is unlocked.
    """

    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        back_to_editor = redirect(
            "rescue:stage_map_editor",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            map_pk=map_.pk,
        )
        new_name = (request.POST.get("name") or "").strip()
        if not new_name:
            messages.error(request, "Enter a name for the new map.")
            return back_to_editor
        try:
            target_stage = Stage.objects.select_related("league", "league__tournament").get(
                pk=request.POST.get("target_stage")
            )
        except Stage.DoesNotExist, ValueError, TypeError:
            messages.error(request, "Choose a target tournament/league/stage.")
            return back_to_editor
        # Permission check first (403), independent of eligibility (which
        # would also reject a locked/wrong-type stage the caller *can*
        # edit) -- callers without any edit right on the target tournament
        # must never learn whether that stage exists or is eligible.
        if (
            not tournaments_editable_by(request.user)
            .filter(pk=target_stage.league.tournament_id)
            .exists()
        ):
            raise PermissionDenied(
                "Only hosts of the target tournament, its region admins "
                "and site admins can save maps there."
            )
        if (
            not _eligible_save_as_stages(request.user, stage.stage_type)
            .filter(pk=target_stage.pk)
            .exists()
        ):
            messages.error(
                request,
                "That stage can't receive a copy right now "
                "(wrong map type, or it already has runs).",
            )
            return back_to_editor
        new_map = RescueMap(
            stage=target_stage,
            name=_unique_map_name(target_stage, new_name),
            width=map_.width,
            length=map_.length,
            height=map_.height,
            duration_seconds=map_.duration_seconds,
            is_finished=map_.is_finished,
            live_victims=map_.live_victims,
            dead_victims=map_.dead_victims,
            definition=copy.deepcopy(map_.definition),
        )
        new_map.save()
        messages.success(request, f'Saved a copy as "{new_map.name}" in {target_stage}.')
        return redirect(
            "rescue:stage_map_editor",
            slug=target_stage.league.tournament.slug,
            abbrev=target_stage.league.abbrev,
            pk=target_stage.pk,
            map_pk=new_map.pk,
        )


class RescueStageMapsPdfView(CapabilityRequiredMixin, StageScopedMixin, View):
    """One PDF page per map in the stage, each a rendered map image with a
    small header strip (map / league / tournament identity).

    A scoreboard-native port of the CMS's ``generateScoreSheetsFromMaps``
    PDF variant (source: rcj-rescue-cms-1/helper/scoreSheetPDFLine2.js:58-96)
    -- the map-only, page-per-map path used when there's no scheduled run
    to pull a team/round/deadline header from. The fuller per-run
    scoresheet booklet (one page per *run*, with that richer header) needs
    a built schedule and is a separate, out-of-scope feature.

    Draft maps (``is_finished`` unset) are left out unless ``?drafts=1``
    asks for them, so a printed stack never carries an unfinished map.

    No new PDF dependency: Pillow (already used for robot photo
    processing, see soccer/inspection_photos.py) writes a list of Image
    objects as one multi-page PDF directly.
    """

    required_caps = Cap.RESCUE_MAPS_VIEW_READY

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        league = self.league
        maps = RescueMap.objects.filter(stage=stage).order_by("name")
        if not (request.GET.get("drafts") == "1" and self.holds(Cap.RESCUE_MAPS_VIEW_DRAFTS)):
            maps = maps.filter(is_finished=True)
        if not maps:
            raise Http404
        renderer = render_maze_map_png if _is_maze_stage(stage) else render_line_map_png
        pages = [compose_scoresheet_page(renderer(map_), map_, stage) for map_ in maps]
        buffer = io.BytesIO()
        pages[0].save(buffer, format="PDF", save_all=True, append_images=pages[1:])
        response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
        response["Content-Disposition"] = (
            f'attachment; filename="{league.abbrev}-{stage.name}-maps.pdf"'
        )
        return response


# ---------------------------------------------------------------------------
# Schedule generation (Bulk Registration -> CSV Import + Generator tabs)
# ---------------------------------------------------------------------------


class RescueScheduleView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Bulk schedule creation: CSV Import + Generator tabs, both funnelling
    into the same preview -> execute commit step (migration plan Phase
    3a-D1). The preview lists every team, map and field."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    template_name = "rescue/schedule.html"

    def _visible_maps(self, stage):
        maps = stage.rescue_maps.all()
        if not self.holds(Cap.RESCUE_MAPS_VIEW_DRAFTS):
            maps = maps.filter(is_finished=True)
        return maps

    def _generator_form(self, stage):
        form = RescueScheduleGeneratorForm(stage=stage)
        if "maps" in form.fields:
            form.fields["maps"].queryset = self._visible_maps(stage).order_by("name")
        return form

    def _session_key(self, stage):
        return f"{_SESSION_PREVIEW_KEY}:{stage.pk}"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        ctx.update(
            {
                "tournament": self.tournament,
                "league": stage.league,
                "stage": stage,
                "has_maps": _is_map_stage(stage),
                "tab": kwargs.get("tab") or self.request.GET.get("tab", "generator"),
                "generator_form": kwargs.get("generator_form") or self._generator_form(stage),
                "csv_form": kwargs.get("csv_form") or RescueCsvImportForm(),
                "preview": self.request.session.get(self._session_key(stage)),
                "round_names": list(
                    RescueRound.objects.filter(tournament=stage.league.tournament_id).values_list(
                        "name", flat=True
                    )
                ),
                "team_names": list(stage.league.teams.values_list("name", flat=True)),
                "map_names": list(self._visible_maps(stage).values_list("name", flat=True)),
                "field_names": list(
                    RescueField.objects.filter(tournament=stage.league.tournament_id).values_list(
                        "name", flat=True
                    )
                ),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        action = request.POST.get("action")
        if action == "generate":
            return self._generate(request, stage)
        if action == "import_csv":
            return self._import_csv(request, stage)
        if action == "execute":
            return self._execute(request, stage)
        raise Http404

    def _generate(self, request, stage):
        form = RescueScheduleGeneratorForm(request.POST, stage=stage)
        if not form.is_valid():
            ctx = self.get_context_data(generator_form=form, tab="generator")
            return self.render_to_response(ctx, status=400)
        data = form.cleaned_data
        try:
            runs = generate_schedule(
                teams=[t.name for t in data["teams"]],
                rounds=[r.name for r in data["rounds"]],
                fields=[f.name for f in data["fields_"]],
                maps=[m.name for m in data["maps"]],
                days=data["days"],
                slot_minutes=data["slot_minutes"],
                small_break_multiplier=data["small_break_multiplier"],
                lunch_minutes=data["lunch_minutes"],
                start_time=data["start_time"],
                schedule_mode=data["schedule_mode"],
                require_maps=_is_map_stage(stage),
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
            ctx = self.get_context_data(generator_form=form, tab="generator")
            return self.render_to_response(ctx, status=400)

        preview = [
            {
                "round": r.round_name,
                "team": r.team_name,
                "map": r.map_name,
                "field": r.field_name,
                "start_time": r.start_time.isoformat(),
                "normalization_group": r.normalization_group,
            }
            for r in runs
        ]
        request.session[self._session_key(stage)] = preview
        messages.info(request, f"Generated {len(preview)} runs. Review, then Execute to commit.")
        return redirect(
            "rescue:stage_schedule",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _import_csv(self, request, stage):
        form = RescueCsvImportForm(request.POST, request.FILES)
        if not form.is_valid():
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)
        raw = request.FILES["file"].read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(raw))
        base_columns = {"Round", "Team", "Field", "StartTime", "NormalizationGroupId"}
        expected = base_columns | {"Map"} if _is_map_stage(stage) else base_columns
        if not expected.issubset(set(reader.fieldnames or [])):
            form.add_error(
                "file",
                "CSV must have columns: " + ", ".join(sorted(expected)),
            )
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)

        tz = _tournament_tz(self.tournament)
        preview = []
        errors = []
        for i, row in enumerate(reader, start=2):
            start_raw = (row.get("StartTime") or "").strip()
            try:
                start = datetime.fromisoformat(start_raw)
            except ValueError:
                errors.append(f"Row {i}: invalid StartTime {start_raw!r} (use ISO 8601).")
                continue
            if timezone.is_naive(start):
                start = timezone.make_aware(start, tz)
            preview.append(
                {
                    "round": (row.get("Round") or "").strip(),
                    "team": (row.get("Team") or "").strip(),
                    "map": (row.get("Map") or "").strip(),
                    "field": (row.get("Field") or "").strip(),
                    "start_time": start.isoformat(),
                    "normalization_group": (row.get("NormalizationGroupId") or "").strip(),
                }
            )
        if errors:
            form.add_error("file", " ".join(errors[:5]))
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)

        request.session[self._session_key(stage)] = preview
        messages.info(request, f"Parsed {len(preview)} rows. Review, then Execute to commit.")
        return redirect(
            "rescue:stage_schedule",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _execute(self, request, stage):
        key = self._session_key(stage)
        preview = request.session.get(key)
        if not preview:
            messages.error(request, "Nothing to execute -- generate or import a schedule first.")
            return redirect(
                "rescue:stage_schedule",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
            )

        tournament_id = stage.league.tournament_id
        rounds_by_name = {
            r.name: r for r in RescueRound.objects.filter(tournament_id=tournament_id)
        }
        fields_by_name = {
            f.name: f for f in RescueField.objects.filter(tournament_id=tournament_id)
        }
        maps_by_name = {m.name: m for m in stage.rescue_maps.all()}
        teams_by_name = {t.name: t for t in stage.league.teams.all()}
        stage_needs_map = _is_map_stage(stage)

        to_create = []
        skipped = []
        for row in preview:
            field = fields_by_name.get(row["field"])
            map_ = maps_by_name.get(row["map"]) if row["map"] else None
            round_ = rounds_by_name.get(row["round"]) if row["round"] else None
            team = teams_by_name.get(row["team"]) if row["team"] else None
            reasons = []
            if field is None:
                reasons.append(f"unknown field '{row['field']}'")
            if stage_needs_map and map_ is None:
                reasons.append(f"unknown map '{row['map']}'")
            if row["round"] and round_ is None:
                reasons.append(f"unknown round '{row['round']}'")
            if row["team"] and team is None:
                reasons.append(f"unknown team '{row['team']}'")
            if reasons:
                skipped.append(f"row {len(skipped) + len(to_create) + 1}: {', '.join(reasons)}")
                continue
            to_create.append(
                RescueRun(
                    stage=stage,
                    round=round_,
                    team=team,
                    field=field,
                    map=map_,
                    start_time=row["start_time"],
                    normalization_group=str(row["normalization_group"]),
                )
            )

        with transaction.atomic():
            RescueRun.objects.bulk_create(to_create)
            del request.session[key]

        if skipped:
            messages.warning(
                request,
                f"Committed {len(to_create)} runs. Skipped {len(skipped)} rows: "
                + "; ".join(skipped),
            )
        else:
            messages.success(request, f"Committed {len(to_create)} runs.")
        return redirect(
            "rescue:stage_runs", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


# ---------------------------------------------------------------------------
# Run overview
# ---------------------------------------------------------------------------


class RescueRunOverviewView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Filterable run browser, replacing the source CMS's single giant
    list+add-form page (migration plan Phase 3a-D2)."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    template_name = "rescue/run_overview.html"
    paginate_by = 50

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        runs = RescueRun.objects.filter(stage=stage).select_related("round", "team", "field", "map")

        round_filter = self.request.GET.getlist("round")
        field_filter = self.request.GET.getlist("field")
        team_query = self.request.GET.get("team", "").strip()
        status_filter = self.request.GET.get("status", "").strip()

        if round_filter:
            runs = runs.filter(round__name__in=round_filter)
        if field_filter:
            runs = runs.filter(field__name__in=field_filter)
        if team_query:
            runs = runs.filter(team__name__icontains=team_query)
        if status_filter:
            runs = runs.filter(status=status_filter)

        paginator = Paginator(runs, self.paginate_by)
        page = paginator.get_page(self.request.GET.get("page"))

        ctx.update(
            {
                "tournament": self.tournament,
                "league": stage.league,
                "stage": stage,
                "has_maps": _is_map_stage(stage),
                "page": page,
                "runs": page.object_list,
                "can_edit_signed": self.holds(Cap.RESULTS_CORRECT),
                "played_statuses": PLAYED_RUN_STATUSES,
                "status_choices": RescueRun.Status.choices,
                "round_names": list(
                    RescueRound.objects.filter(tournament=stage.league.tournament_id).values_list(
                        "name", flat=True
                    )
                ),
                "field_names": list(
                    RescueField.objects.filter(tournament=stage.league.tournament_id).values_list(
                        "name", flat=True
                    )
                ),
                "selected_rounds": round_filter,
                "selected_fields": field_filter,
                "team_query": team_query,
                "selected_status": status_filter,
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        """Bulk-delete selected runs that have not been played. Played runs
        (``PLAYED_RUN_STATUSES``) carry a result, so they are skipped and
        counted in the message instead of being deleted."""
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        ids = request.POST.getlist("run_id")
        with transaction.atomic():
            selected = RescueRun.objects.filter(stage=stage, pk__in=ids)
            selected_count = selected.count()
            _total, per_model = selected.exclude(status__in=PLAYED_RUN_STATUSES).delete()
        deleted = per_model.get(RescueRun._meta.label, 0)
        skipped = selected_count - deleted
        messages.success(request, f"Deleted {deleted} run(s).")
        if skipped:
            messages.warning(
                request,
                f"Skipped {skipped} played run(s) (running, scored or signed); "
                "played runs are not deleted.",
            )
        return redirect(
            "rescue:stage_runs", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


class RescueRunEditView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Edit one run's schedule/status/score fields from the run overview.

    A SIGNED run (the team has signed off on the result) can only be
    changed by a host or the rescue committee. Callers without
    ``Cap.SCHEDULE_EDIT`` cannot change round, team, field, map or start
    time. POST re-reads the run under
    a row lock and refuses a form opened before the run's last save (the
    hidden ``version``, see :func:`rescue.run_writes.run_version`), so a
    stale form never overwrites e.g. a judge's score or a sign-off."""

    required_caps = Cap.RESULTS_ENTER

    template_name = "rescue/run_edit.html"

    def _get_run(self, stage):
        return get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)

    def _refuse_signed(self, request, stage, run):
        """Redirect with an error when the caller cannot correct a signed run."""
        if run.status != RescueRun.Status.SIGNED or self.holds(Cap.RESULTS_CORRECT):
            return None
        messages.error(
            request, "This run is signed. Only a host or the rescue committee can change it."
        )
        return self._runs_redirect(stage)

    def _runs_redirect(self, stage):
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def _form_kwargs(self):
        return {
            "can_schedule": self.holds(Cap.SCHEDULE_EDIT),
            "can_view_draft_maps": self.holds(Cap.RESCUE_MAPS_VIEW_DRAFTS),
        }

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        run = self._get_run(stage)
        if refused := self._refuse_signed(request, stage, run):
            return refused
        form = RescueRunForm(instance=run, stage=stage, **self._form_kwargs())
        return render(request, self.template_name, self._context(stage, run, form))

    def post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        with transaction.atomic():
            run = lock_run(stage, self.kwargs["run_pk"])
            if refused := self._refuse_signed(request, stage, run):
                return refused
            if request.POST.get("version") != run_version(run):
                messages.error(
                    request,
                    f"This run was changed after you opened the form (now "
                    f"{run.get_status_display()}, score {run.score}). Your changes were not "
                    "saved; check the current values and save again.",
                )
                form = RescueRunForm(instance=run, stage=stage, **self._form_kwargs())
                return render(
                    request, self.template_name, self._context(stage, run, form), status=409
                )
            form = RescueRunForm(request.POST, instance=run, stage=stage, **self._form_kwargs())
            if form.is_valid():
                form.save()
                messages.success(request, "Run updated.")
                return self._runs_redirect(stage)
        return render(request, self.template_name, self._context(stage, run, form), status=400)

    def _context(self, stage, run, form):
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "form": form,
            "run_version": run_version(run),
        }


# ---------------------------------------------------------------------------
# Ranking (migration plan Phase 3: ranking modes)
# ---------------------------------------------------------------------------


def _can_view_ranking(staff, league, disclose):
    """Undisclosed rankings need the league-scoped ranking visibility capability."""
    return disclose or Cap.RANKING_VIEW_UNDISCLOSED in staff.caps(league)


class RescueRankingView(PublicOrMemberMixin, StageScopedMixin, TemplateView):
    """Team standings for a Rescue run stage. Host can configure
    mode/best-N/disclose inline; everyone else sees the computed table only
    when the stage is disclosed (or they're a member)."""

    template_name = "rescue/ranking.html"

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        config = getattr(stage, "rescue_ranking_config", None)
        disclose = config.disclose if config else False
        can_edit = Cap.LEAGUE_CONFIGURE in self.staff.caps(stage.league)
        if not _can_view_ranking(self.staff, stage.league, disclose):
            raise Http404
        rows, mode, best_n = compute_ranking(stage, config=config)
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": stage.league,
                "stage": stage,
                "rows": rows,
                "mode": mode,
                "mode_label": RescueRankingConfig.Mode(mode).label,
                "best_n": best_n,
                "disclose": disclose,
                "can_edit": can_edit,
                "config_form": RescueRankingConfigForm(instance=config) if can_edit else None,
            },
        )

    def post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        if Cap.LEAGUE_CONFIGURE not in self.staff.caps(stage.league):
            raise PermissionDenied(
                role_denied_message("Rescue committee and hosts", self.tournament)
            )
        config, _created = RescueRankingConfig.objects.get_or_create(stage=stage)
        form = RescueRankingConfigForm(request.POST, instance=config)
        if form.is_valid():
            form.save()
            messages.success(request, "Ranking settings saved.")
        else:
            messages.error(request, "Could not save ranking settings.")
        return redirect(
            "rescue:stage_ranking",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )


class RescueRankingPrintView(PublicOrMemberMixin, StageScopedMixin, TemplateView):
    """Standalone, chrome-free standings page for Ctrl+P -> "Save as PDF"
    (source: CMS ``admin/rankingPrint/<type>_<rule>.pug``, its own
    dedicated print layout reached from the "Print ranking" button on
    ``admin/games.pug`` -- the source never generates a PDF binary
    server-side for rankings either, only for map scoresheets
    (``helper/scoreSheetPDFLine2.js`` etc.); this mirrors that exactly
    rather than inventing a new server-rendered-PDF code path).

    Same visibility rule as :class:`RescueRankingView`: undisclosed
    rankings stay staff-only even on a public tournament."""

    template_name = "rescue/ranking_print.html"

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        config = getattr(stage, "rescue_ranking_config", None)
        disclose = config.disclose if config else False
        if not _can_view_ranking(self.staff, stage.league, disclose):
            raise Http404
        rows, mode, best_n = compute_ranking(stage, config=config)
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": stage.league,
                "stage": stage,
                "rows": rows,
                "mode": mode,
                "mode_label": RescueRankingConfig.Mode(mode).label,
                "best_n": best_n,
                "generated_at": timezone.now(),
            },
        )
