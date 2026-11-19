"""Scoreboard-native Rescue HTML views."""

import copy
import csv
import io
import json
from contextlib import nullcontext
from datetime import datetime

from auditlog.models import LogEntry
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, ProtectedError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.generic import TemplateView, View
from django.views.generic.edit import CreateView

from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.audit import created_changes, import_context, log_bulk
from core.crud import FailedSaveStatusMixin
from core.csv_import import ParsedImport, decode_upload
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    StageScopedMixin,
    archived_response,
    role_denied_message,
)
from core.models import League, Stage, tournament_tz
from core.nav import safe_next_url
from core.roles import Cap, Sport
from core.scopes import tournaments_editable_by
from inspection.gate_views import confirm_conditions_post
from inspection.rules import block_message
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LABELS,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.forms import (
    RescueCsvImportForm,
    RescueDiscloseForm,
    RescueFieldForm,
    RescueMapCreateForm,
    RescueMapEditorForm,
    RescueMapImportForm,
    RescueMazeMapEditorForm,
    RescueMazeMapImportForm,
    RescueRoundForm,
    RescueRunForm,
    RescueScheduleGeneratorForm,
    RescueStageForm,
    normalize_line_map_definition,
    normalize_maze_map_definition,
)
from rescue.inspection_gate import KIND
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
from soccer.views.standings import switch_context, switch_redirect

_SESSION_PREVIEW_KEY = "rescue_schedule_preview"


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


def _tournament_names(model, stage):
    """Names of ``stage``'s tournament-wide rounds or fields (``model``)."""
    return list(
        model.objects.filter(tournament=stage.league.tournament_id).values_list("name", flat=True)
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
    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/maps_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        league = _require_rescue_league(self.league)
        maps = list(stage.rescue_maps.annotate(run_count=Count("runs")).order_by("name"))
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
    required_caps = Cap.LEAGUE_CONFIGURE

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

    required_caps = Cap.LEAGUE_CONFIGURE

    def _get_map(self, stage):
        return get_object_or_404(RescueMap, pk=self.kwargs["map_pk"], stage=stage)

    def _form_class(self, stage):
        return RescueMazeMapEditorForm if _is_maze_stage(stage) else RescueMapEditorForm

    def _template_name(self, stage):
        return "rescue/maze_map_editor.html" if _is_maze_stage(stage) else "rescue/map_editor.html"

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = self._get_map(stage)
        form = self._form_class(stage)(instance=map_)
        return render(request, self._template_name(stage), self._context(stage, map_, form))

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
        map_ = get_object_or_404(
            RescueMap.objects.select_for_update(), pk=kwargs["map_pk"], stage=stage
        )
        back_to_editor = redirect(
            "rescue:stage_map_editor",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            map_pk=map_.pk,
        )
        if _map_has_locked_runs(map_):
            messages.error(request, "Maps cannot be edited after a run has started.")
            return back_to_editor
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
            return back_to_editor
        return render(
            request, self._template_name(stage), self._context(stage, map_, form), status=400
        )

    def _context(self, stage, map_, form):
        is_maze = _is_maze_stage(stage)
        normalizer = normalize_maze_map_definition if is_maze else normalize_line_map_definition
        import_form_class = RescueMazeMapImportForm if is_maze else RescueMapImportForm
        caps = self.staff.caps(stage.league)
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "map": map_,
            "form": form,
            "map_definition": normalizer(map_.definition or {}, instance=map_),
            "import_form": import_form_class(instance=map_),
            "caps": caps,
            "save_as_stages": (
                _eligible_save_as_stages(self.request.user, stage.stage_type)
                if Cap.TOURNAMENT_MAPS_COPY in caps
                else Stage.objects.none()
            ),
        }


class RescueMapExportView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Download a map's tile/cell definition as JSON (mirrors the CMS
    editor's "Export JSON" toolbar button)."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        common = {
            "name": map_.name,
            "width": map_.width,
            "length": map_.length,
            "height": map_.height,
            "duration": map_.duration_seconds,
            "finished": map_.is_finished,
        }
        is_maze = _is_maze_stage(stage)
        normalizer = normalize_maze_map_definition if is_maze else normalize_line_map_definition
        payload = normalizer(map_.definition or {}, instance=map_)
        payload.update(common)
        if not is_maze:
            payload["victims"] = {"live": map_.live_victims, "dead": map_.dead_victims}
        response = HttpResponse(json.dumps(payload, indent=2), content_type="application/json")
        # Host-typed names: the helper quotes or RFC 5987-encodes them, so quotes, line
        # breaks and non-ASCII letters cannot break the header.
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{map_.name}.json"
        )
        return response


class RescueMapImportView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Import a previously exported map JSON into an existing map row
    (mirrors the CMS editor's "Import JSON" toolbar button)."""

    required_caps = Cap.LEAGUE_CONFIGURE

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
        map_ = get_object_or_404(
            RescueMap.objects.select_for_update(), pk=kwargs["map_pk"], stage=stage
        )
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
                    with import_context("rescue_map_json"), transaction.atomic():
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


class RescueMapSaveAsView(CapabilityRequiredMixin, StageScopedMixin, View):
    """ "Save As" toolbar action: deep-copies a map's full JSON definition
    into a brand-new ``RescueMap`` row, optionally in a different
    tournament's stage that the caller also administers.

    Source: rcj-rescue-cms-1's line_2026.pug:60-100 / maze_2026.pug:55-100
    "Save As" modal + line_2026.js:767-820 ``saveMapAs()``. The CMS scopes
    the target picker to one flat "competition" select and keeps the
    league id fixed across the copy; Django's League belongs to exactly
    one Tournament, so the equivalent flat picker here is a target
    *Stage* (see ``_eligible_save_as_stages``).

    Gated by ``Cap.TOURNAMENT_MAPS_COPY`` on the *source* tournament (matches the
    CMS's host-only mapEditor route). The *target* tournament additionally
    needs its own edit-rights check below -- Save As can cross tournament
    boundaries, and a host of tournament A must not be able to drop maps
    into tournament B merely because A is unlocked.
    """

    required_caps = Cap.TOURNAMENT_MAPS_COPY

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
        new_map = RescueMap.objects.create(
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
    processing, see inspection/photos.py) writes a list of Image
    objects as one multi-page PDF directly.
    """

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        league = self.league
        maps = RescueMap.objects.filter(stage=stage).order_by("name")
        if request.GET.get("drafts") != "1":
            maps = maps.filter(is_finished=True)
        maps = list(maps)
        if not maps:
            raise Http404
        renderer = render_maze_map_png if _is_maze_stage(stage) else render_line_map_png
        pages = [compose_scoresheet_page(renderer(map_), map_, stage) for map_ in maps]
        buffer = io.BytesIO()
        pages[0].save(buffer, format="PDF", save_all=True, append_images=pages[1:])
        response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{league.abbrev}-{stage.name}-maps.pdf"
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

    def _session_key(self, stage):
        return f"{_SESSION_PREVIEW_KEY}:{stage.pk}"

    def _imported_key(self, stage):
        """Set while the stashed preview came from a CSV (its runs are logged as imported)."""
        return f"{self._session_key(stage)}:csv"

    def _schedule_redirect(self, stage):
        return redirect(
            "rescue:stage_schedule",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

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
                "generator_form": kwargs.get("generator_form")
                or RescueScheduleGeneratorForm(stage=stage),
                "csv_form": kwargs.get("csv_form") or RescueCsvImportForm(),
                "preview": self.request.session.get(self._session_key(stage)),
                "round_names": _tournament_names(RescueRound, stage),
                "map_names": list(stage.rescue_maps.values_list("name", flat=True)),
                "field_names": _tournament_names(RescueField, stage),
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
        request.session[self._slot_key(stage)] = data["slot_minutes"]
        request.session.pop(self._imported_key(stage), None)
        messages.info(request, f"Generated {len(preview)} runs. Review, then Execute to commit.")
        return self._schedule_redirect(stage)

    def _import_csv(self, request, stage):
        form = RescueCsvImportForm(request.POST, request.FILES)
        if not form.is_valid():
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)
        raw = decode_upload(request.FILES["file"])
        if isinstance(raw, ParsedImport):
            form.add_error("file", " ".join(raw.file_errors))
            ctx = self.get_context_data(csv_form=form, tab="csv")
            return self.render_to_response(ctx, status=400)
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

        tz = tournament_tz(self.tournament)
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
        request.session.pop(self._slot_key(stage), None)
        request.session[self._imported_key(stage)] = True
        messages.info(request, f"Parsed {len(preview)} rows. Review, then Execute to commit.")
        return self._schedule_redirect(stage)

    def _slot_key(self, stage):
        return f"{self._session_key(stage)}:slot"

    def _record_slot_length(self, request, stage, preview):
        """A generated schedule's slot length becomes its rounds' run length (the one team
        events check overlaps against). An imported schedule carries none and changes nothing."""
        minutes = request.session.get(self._slot_key(stage))
        if not minutes:
            return
        names = {row["round"] for row in preview}
        for round_ in RescueRound.objects.filter(
            tournament=self.tournament, name__in=names
        ).exclude(slot_minutes=minutes):
            round_.slot_minutes = minutes
            round_.save(update_fields=["slot_minutes"])

    def _execute(self, request, stage):
        key = self._session_key(stage)
        preview = request.session.get(key)
        if not preview:
            messages.error(request, "Nothing to execute -- generate or import a schedule first.")
            return self._schedule_redirect(stage)

        imported = request.session.get(self._imported_key(stage), False)
        marker = import_context("rescue_csv") if imported else nullcontext()
        with marker, transaction.atomic():
            lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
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

            RescueRun.objects.bulk_create(to_create)
            log_bulk(
                to_create,
                action=LogEntry.Action.CREATE,
                actor=request.user,
                changes_for=created_changes,
            )
            self._record_slot_length(request, stage, preview)
            del request.session[key]
            request.session.pop(self._slot_key(stage), None)
            request.session.pop(self._imported_key(stage), None)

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
        runs = RescueRun.objects.filter(stage=stage).select_related(
            "round", "team", "field", "map", "stage__league__tournament"
        )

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
        blocks = KIND.blocks(page.object_list)
        for run in page.object_list:
            clearance = blocks.get(run.pk, [None])[0]
            run.inspection_pill = (
                None if clearance is None else ("blocked" if clearance.blocked else "not inspected")
            )

        ctx.update(
            {
                "tournament": self.tournament,
                "league": stage.league,
                "stage": stage,
                "has_maps": _is_map_stage(stage),
                "page": page,
                "runs": page.object_list,
                "played_statuses": PLAYED_RUN_STATUSES,
                "status_choices": RescueRun.Status.choices,
                "round_names": _tournament_names(RescueRound, stage),
                "field_names": _tournament_names(RescueField, stage),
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


_PLAY_FIELDS = ("status", "score", "time_seconds", "adjustment")

#: Statuses a blocked run may still take: not played (Pending, Ready) or Cancelled. A no-show
#: needs no inspection, and a cancelled run can be put back on the schedule.
_SCHEDULE_STATUSES = (*RescueRun.UNPLAYED_STATUSES, RescueRun.Status.CANCELLED)


def _lock_play_fields(form) -> None:
    """Disable the result fields while inspection blocks the run (a schedule-only edit stays
    possible) and narrow the status to the run's own or a ``_SCHEDULE_STATUSES`` one. A disabled
    field ignores what is posted and keeps the run's value, so a browser that omits the disabled
    controls still saves the rest."""
    for name in _PLAY_FIELDS[1:]:
        form.fields[name].disabled = True
    keep = (form.initial.get("status"), *_SCHEDULE_STATUSES)
    status = form.fields["status"]
    status.choices = [(value, label) for value, label in status.choices if value in keep]


def _posts_play_change(form) -> bool:
    """Whether the validated ``form`` carries a changed status or result: a form opened before
    inspection blocked the run, or a hand-made request (a disabled field never reports a
    change). A move to a ``_SCHEDULE_STATUSES`` status is not playing."""
    return any(
        name in form.changed_data
        and not (name == "status" and form.data[name] in _SCHEDULE_STATUSES)
        for name in _PLAY_FIELDS
    )


def _run_as_posted(form, saved_status):
    """The run as the validated ``form`` would save it, for the gate: the posted team and start
    time, so a team or a day changed in the same POST as a score is gated too, at the run's
    ``saved_status``. A cancelled run the POST reopens is asked about as pending (cancelling
    skips the gate, playing again does not); a played run keeps its status, so correcting a
    result stays possible, and moving it to another team is not gated either."""
    run = copy.copy(form.instance)
    run.status = saved_status
    if saved_status == RescueRun.Status.CANCELLED and form.data.get("status", saved_status) != (
        saved_status
    ):
        run.status = RescueRun.Status.PENDING
    return run


class RescueRunEditView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Edit one run's schedule/status/score fields from the run overview.

    POST re-reads the run under a row lock and refuses a form opened before the
    run's last save (the hidden ``version``, see
    :func:`rescue.run_writes.run_version`), so a stale form never overwrites e.g. a
    score or a sign-off."""

    required_caps = Cap.RESULTS_ENTER

    template_name = "rescue/run_edit.html"

    def _get_run(self, stage):
        return get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)

    def _runs_redirect(self, stage):
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        run = self._get_run(stage)
        form = RescueRunForm(instance=run, stage=stage)
        if any(b.blocked for b in KIND.block(run)):
            _lock_play_fields(form)
        return render(request, self.template_name, self._context(stage, run, form))

    def post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        with transaction.atomic():
            run = lock_run(stage, self.kwargs["run_pk"])
            if request.POST.get("version") != run_version(run):
                messages.error(
                    request,
                    f"This run was changed after you opened the form (now "
                    f"{run.get_status_display()}, score {run.score}). Your changes were not "
                    "saved; check the current values and save again.",
                )
                form = RescueRunForm(instance=run, stage=stage)
                return render(
                    request, self.template_name, self._context(stage, run, form), status=409
                )
            form = RescueRunForm(request.POST, instance=run, stage=stage)
            saved_status = run.status  # validating writes the posted status onto ``run``
            # A form rendered locked (the run's team was blocked) omits its disabled result
            # fields: an edit keeps the run's values for them.
            for name in _PLAY_FIELDS:
                if name not in request.POST:
                    form.fields[name].disabled = True
            form.is_valid()
            blocks = [b for b in KIND.block(_run_as_posted(form, saved_status)) if b.blocked]
            if blocks and _posts_play_change(form):
                messages.error(request, f"Inspection: {block_message(blocks)}")
                run.refresh_from_db()  # back to what validating overwrote
                locked = RescueRunForm(instance=run, stage=stage)
                _lock_play_fields(locked)
                return render(
                    request, self.template_name, self._context(stage, run, locked), status=400
                )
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
            **KIND.panel(run, self.staff.caps(stage.league), next_url=self.request.path),
        }


class RescueRunInspectionConfirmView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, StageScopedMixin, View
):
    """POST: tick off the open inspection conditions of a run's team at that run."""

    required_caps = Cap.RESULTS_ENTER

    def locked_post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        caps = self.staff.caps(stage.league)
        if Cap.INSPECTION_RECORD not in caps and Cap.INSPECTION_OVERRIDE not in caps:
            raise PermissionDenied
        run = get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)
        confirm_conditions_post(request, KIND, run)
        return redirect(
            safe_next_url(request)
            or reverse(
                "rescue:stage_runs",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                },
            )
        )


# ---------------------------------------------------------------------------
# Ranking (migration plan Phase 3: ranking modes)
# ---------------------------------------------------------------------------


def _can_view_ranking(staff, league, disclose):
    """Undisclosed rankings need the league-scoped ranking visibility capability."""
    return disclose or Cap.RANKING_VIEW_UNDISCLOSED in staff.caps(league)


def ranking_stages(staff, league):
    """The league's run stages whose ranking ``staff`` may see, in order (the Stage filter)."""
    stages = (
        Stage.objects.filter(league=league, stage_type__in=RUN_STAGE_TYPES)
        .select_related("rescue_ranking_config")
        .order_by("order")
    )
    return [
        s
        for s in stages
        if _can_view_ranking(
            staff,
            league,
            getattr(s, "rescue_ranking_config", None) is not None
            and s.rescue_ranking_config.disclose,
        )
    ]


def _ranking_context(staff, tournament, stage):
    """Shared standings context for the ranking and print views; 404s when
    ``staff`` may not see this stage's ranking (see ``_can_view_ranking``).
    Returns ``(config, context)``."""
    config = getattr(stage, "rescue_ranking_config", None)
    disclose = config.disclose if config else False
    if not _can_view_ranking(staff, stage.league, disclose):
        raise Http404
    rows, mode, best_n = compute_ranking(stage, config=config)
    return config, {
        "tournament": tournament,
        "league": stage.league,
        "stage": stage,
        "rows": rows,
        "mode": mode,
        "mode_label": RescueRankingConfig.Counting(mode).label,
        "best_n": best_n,
        "disclose": disclose,
    }


class RescueRankingView(PublicOrMemberMixin, StageScopedMixin, TemplateView):
    """Team standings for a Rescue run stage. Host can configure
    mode/best-N/disclose inline; everyone else sees the computed table only
    when the stage is disclosed (or they're a member)."""

    template_name = "rescue/ranking.html"

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        stages = ranking_stages(self.staff, stage.league)
        switched = switch_redirect(request, stage.league, stage, stages, "rescue:stage_ranking")
        if switched is not None:
            return switched
        config, ctx = _ranking_context(self.staff, self.tournament, stage)
        caps = self.staff.caps(stage.league)
        ctx["caps"] = caps
        ctx["config_form"] = (
            RescueDiscloseForm(instance=config) if Cap.LEAGUE_CONFIGURE in caps else None
        )
        ctx.update(switch_context(stage.league, stages, ctx["rows"]))
        return render(request, self.template_name, ctx)

    def check_write_permission(self):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        if Cap.LEAGUE_CONFIGURE not in self.staff.caps(stage.league):
            raise PermissionDenied(
                role_denied_message("Rescue committee and hosts", self.tournament)
            )

    def post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        config, _created = RescueRankingConfig.objects.get_or_create(stage=stage)
        form = RescueDiscloseForm(request.POST, instance=config)
        if form.is_valid():
            form.save()
            messages.success(request, "Disclosure saved.")
        else:
            messages.error(request, "Could not save the disclosure.")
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
        _config, ctx = _ranking_context(self.staff, self.tournament, stage)
        ctx["generated_at"] = timezone.now()
        return render(request, self.template_name, ctx)
