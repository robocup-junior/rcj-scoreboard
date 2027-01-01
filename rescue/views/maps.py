"""Rescue map views: list, editor, import/export, save-as and the scoresheet PDF."""

import copy
import io
import json
from contextlib import suppress
from itertools import groupby

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, ProtectedError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.generic import TemplateView, View

from core.activity.audit import import_context
from core.archive import lock_tournament
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.models import Stage, tournament_tz
from core.numbering import natural_name_key
from core.roles import Cap
from core.scopes import tournaments_editable_by
from rescue.constants import RESCUE_APP_LABEL
from rescue.elements import embed
from rescue.forms import (
    RescueMapCreateForm,
    RescueMapEditorForm,
    RescueMapImportForm,
    RescueMazeMapEditorForm,
)
from rescue.map_render import (
    LINE_PITCH_PX,
    MAZE_PITCH_PX,
    render_line_map_png,
    render_maze_map_png,
)
from rescue.maps import format as map_format
from rescue.maps import maps_pdf
from rescue.maps import model as map_model
from rescue.maps.elements import LINE, MAZE
from rescue.models import RescueMap, RescueRun
from rescue.views.guards import (
    _is_maze_stage,
    _require_map_stage,
    _require_rescue_league,
    _require_rescue_stage,
)
from rescue.views.map_elements import (
    line_builder_context,
    map_cards,
    maze_builder_context,
)


def _editor_url(tournament, stage, map_):
    return reverse(
        "rescue:stage_map_editor",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _saved_key(map_):
    """Session key of the time a map was just saved at, for the editor's "Saved" pill."""
    return f"rescue-map-saved:{map_.pk}"


def _map_has_locked_runs(map_):
    return map_.runs.filter(status__in=RescueRun.PLAYED_STATUSES).exists()


def _unique_map_name(stage, base_name, exclude_pk=None):
    qs = RescueMap.objects.filter(stage=stage)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    taken = set(qs.values_list("name", flat=True))
    candidate = base_name
    suffix = 2
    while candidate in taken:
        candidate = f"{base_name} {suffix}"
        suffix += 1
    return candidate


def _eligible_save_as_stages(user, rescue_type):
    """Stages that may receive a "Save As" copy.

    The caller must have edit rights on the owning tournament
    (``scopes.tournaments_editable_by``), which must not be archived
    (an archived tournament is read-only), the stage must be a Rescue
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
            league__tournament__is_archived=False,
            league_app=RESCUE_APP_LABEL,
            stage_type=rescue_type,
        )
        .exclude(rescue_runs__status__in=RescueRun.PLAYED_STATUSES)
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
        maps = sorted(stage.rescue_maps.annotate(run_count=Count("runs")), key=natural_name_key)
        ctx.update(
            {
                "tournament": self.tournament,
                "league": league,
                "stage": stage,
                "maps": maps,
                "ready_count": sum(map_.is_finished for map_ in maps),
                "paper_choices": [(key, key.upper()) for key in maps_pdf.PAPERS],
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

    def _form(self, stage, *args, **kwargs):
        form = RescueMazeMapEditorForm if _is_maze_stage(stage) else RescueMapEditorForm
        return form(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = self._get_map(stage)
        form = self._form(stage, instance=map_)
        return render(request, "rescue/map_editor.html", self._context(stage, map_, form))

    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        if request.POST.get("action") == "elements_preview":
            # Read-only builder cards for the definition on screen: no tournament lock or write.
            self._get_map(stage)
            return self._elements_cards(request, stage)
        return self._locked_post(request, stage, **kwargs)

    @transaction.atomic
    def _locked_post(self, request, stage, **kwargs):
        lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
        map_ = get_object_or_404(
            RescueMap.objects.select_for_update(), pk=kwargs["map_pk"], stage=stage
        )
        back_to_editor = redirect(_editor_url(self.tournament, stage, map_))
        if _map_has_locked_runs(map_):
            if request.POST.get("action") == "duplicate":  # the saved map, never what is on screen
                return self._duplicate(request, stage, map_)
            messages.error(request, "Maps cannot be edited after a run has started.")
            return back_to_editor
        form = self._form(stage, request.POST, instance=map_)
        if form.is_valid():
            if request.POST.get("action") == "duplicate":
                return self._duplicate(request, stage, form.save(commit=False))
            saved = form.save()
            when = timezone.localtime(saved.updated_at, tournament_tz(self.tournament))
            request.session[_saved_key(map_)] = when.strftime("%H:%M %Z")
            messages.success(request, "Map saved.")
            return back_to_editor
        return render(
            request,
            "rescue/map_editor.html",
            self._context(stage, map_, form),
            status=form.invalid_status,
        )

    def _duplicate(self, request, stage, source):
        """A new map from ``source`` (the form's unsaved edits, or the saved map when it is locked)."""
        with suppress(map_format.MapFormatError):  # a stored definition that is no map stays
            document = embed.up_to_date(map_format.read(source.definition), stage)
            source.definition = map_model.for_stage(document, stage)
        source.pk = None
        source.stage = stage
        source.name = _unique_map_name(stage, f"{source.name} copy")
        source.is_finished, source.course_check = False, {}  # a copy is checked on its own (D95)
        source.save()
        messages.success(request, "Map duplicated.")
        return redirect(
            "rescue:stage_map_editor",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            map_pk=source.pk,
        )

    def _elements_cards(self, request, stage):
        raw = request.POST.get("definition_json") or ""
        try:
            document = map_format.read(json.loads(raw))
            cards = map_cards(stage, document, MAZE if _is_maze_stage(stage) else LINE)
        except map_format.MapFormatError as exc:
            return HttpResponse(str(exc), status=400)
        except ValueError, TypeError, ValidationError:
            return HttpResponse("The map on screen could not be read.", status=400)
        return render(request, "rescue/_map_elements_cards.html", {"cards": cards})

    def _context(self, stage, map_, form):
        is_maze = _is_maze_stage(stage)
        caps = self.staff.caps(stage.league)
        save_as = (
            _eligible_save_as_stages(self.request.user, stage.stage_type)
            if Cap.TOURNAMENT_MAPS_COPY in caps
            else Stage.objects.none()
        )
        locked = _map_has_locked_runs(map_)
        stored = {
            **map_model.load(map_),
            "name": map_.name,
            "finished": map_.is_finished,
        }
        document = stored if locked else map_model.for_stage(stored, stage)
        # A stale form stops before its league-specific clean() runs. Only give
        # the builder a draft that passes the same document check as an import.
        if form.is_bound and (draft := form.cleaned_data.get("definition_json")):
            with suppress(map_format.MapFormatError):
                document = map_model.for_stage(
                    map_format.read({**draft, "league": stage.stage_type}), stage
                )
        if is_maze:
            builder = maze_builder_context(stage, document, map_row=map_, locked=locked)
        else:
            builder = line_builder_context(
                stage, document, map_row=map_, locked=locked, user=self.request.user
            )
        builder["builder_environment"].update(
            # Whether the page differs from the stored map: a draft that was not saved, or a start
            # or league type the map is shown with but does not hold yet.
            unsaved=form.is_bound
            or (
                not locked
                and map_format.is_map(map_.definition)
                and map_model.outdated(stored, stage)
            ),
            savedAt="" if form.is_bound else self.request.session.pop(_saved_key(map_), ""),
        )
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "map": map_,
            "form": form,
            "locked": locked,
            **builder,
            "import_form": RescueMapImportForm(instance=map_),
            "caps": caps,
            "save_as_stages": save_as,
            # The Save As target pick list: the stages under their tournament.
            "save_as_choices": [
                (tournament.name, [(s.pk, f"{s.league.abbrev} / {s.name}") for s in stages])
                for tournament, stages in groupby(save_as, key=lambda s: s.league.tournament)
            ],
        }


class RescueMapExportView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Download a map as a map file (``rcj-rescue-map``, the format the Import button reads)."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        document = {
            **map_model.load(map_),
            "name": map_.name,
            "finished": map_.is_finished,
        }
        response = HttpResponse(map_format.export(document), content_type="application/json")
        # Host-typed names: the helper quotes or RFC 5987-encodes them, so quotes, line
        # breaks and non-ASCII letters cannot break the header.
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{map_.name}.json"
        )
        return response


class RescueMapPngView(CapabilityRequiredMixin, StageScopedMixin, View):
    """The saved map as a PNG, one floor (``?floor=0``, counted from 0): what the page's PNG button
    downloads. Drawn on the server from the document (:mod:`rescue.map_render`)."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        document = map_model.load(map_)
        try:
            floor = int(request.GET.get("floor", 0))
        except ValueError:
            raise Http404 from None
        if not 0 <= floor < document["size"]["floors"]:
            raise Http404("This map has no such floor.")
        renderer = render_maze_map_png if _is_maze_stage(stage) else render_line_map_png
        buffer = io.BytesIO()
        renderer(document, floor=floor).save(buffer, format="PNG")
        response = HttpResponse(buffer.getvalue(), content_type="image/png")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{map_.name}-floor-{floor + 1}.png"
        )
        return response


class RescueMapImportView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Import a map file into an existing map row of the same league."""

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
            form = RescueMapImportForm(request.POST, request.FILES, instance=map_)
            if not form.is_valid():
                if form.stale:
                    return render(
                        request,
                        "crud/conflict.html",
                        {
                            "error": " ".join(form.non_field_errors()),
                            "settings": {"File to import": request.FILES["file"].name}
                            if "file" in request.FILES
                            else {},
                            "latest_url": _editor_url(self.tournament, stage, map_),
                        },
                        status=409,
                    )
                messages.error(
                    request, f"Could not import that file. {' '.join(form.errors.get('file', []))}"
                )
            else:
                self._import(request, stage, map_, form.cleaned_data["file"])
        return redirect(_editor_url(self.tournament, stage, map_))

    def _import(self, request, stage, map_, document):
        imported_name = document["name"] or map_.name
        if imported_name != map_.name:
            unique_name = _unique_map_name(stage, imported_name, exclude_pk=map_.pk)
            if unique_name != imported_name:
                messages.info(
                    request,
                    f'A map named "{imported_name}" already exists in this stage; '
                    f'imported as "{unique_name}".',
                )
            imported_name = unique_name
        size = document["size"]
        map_.name = imported_name[: RescueMap._meta.get_field("name").max_length]
        map_.width, map_.length, map_.height = size["width"], size["length"], size["floors"]
        if document["league"] == "line":
            map_.live_victims, map_.dead_victims = (
                document["victims"][k] for k in ("live", "dead")
            )
        document = map_model.for_stage(embed.up_to_date(document, stage), stage)
        map_.definition = {**document, "finished": False}  # ready comes from the check (D95)
        try:
            with import_context("rescue_map_json"), transaction.atomic():
                map_.save()
        except IntegrityError:
            messages.error(request, f'A map named "{imported_name}" already exists in this stage.')
        else:
            messages.success(request, "Map imported.")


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
        back_to_editor = redirect(_editor_url(self.tournament, stage, map_))
        new_name = (request.POST.get("name") or "").strip()
        if not new_name:
            messages.error(request, "Enter a name for the new map.")
            return back_to_editor
        # Looked up among the tournaments the caller can edit, independent of
        # eligibility (which would also reject a locked/wrong-type stage the
        # caller *can* edit): a stage of any other tournament gets the answer
        # a missing one gets, so the caller never learns whether it exists.
        try:
            target_stage = Stage.objects.select_related("league", "league__tournament").get(
                pk=request.POST.get("target_stage"),
                league__tournament__in=tournaments_editable_by(request.user),
            )
        except Stage.DoesNotExist, ValueError, TypeError:
            messages.error(request, "Choose a target tournament/league/stage.")
            return back_to_editor
        with transaction.atomic():
            # Dispatch checked the archive of the source tournament only; an
            # archived target answers 423 like any other write to it (#213).
            lock_tournament(target_stage.league.tournament_id)
            map_.refresh_from_db()  # a type saved meanwhile is read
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
            definition = copy.deepcopy(map_.definition)
            with suppress(map_format.MapFormatError):  # as for a duplicate
                document = embed.up_to_date(map_format.read(definition), target_stage)
                definition = map_model.for_stage(document, target_stage)
            new_map = RescueMap.objects.create(
                stage=target_stage,
                name=_unique_map_name(target_stage, new_name),
                width=map_.width,
                length=map_.length,
                height=map_.height,
                live_victims=map_.live_victims,
                dead_victims=map_.dead_victims,
                definition=definition,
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
    """The maps of the stage as one PDF to print, one map to a page (:mod:`rescue.maps.maps_pdf`: A4 or
    ``?paper=a3``, the orientation and a whole 1:n scale chosen per map, a header and a footer with the
    scale and a scale bar).

    ``?maps=<id>`` (repeat it) prints just those maps of the stage, drafts included, in the list's
    order; with none, the finished maps, so a printed stack never carries an unfinished map unasked. Only floor 0 is drawn (the footer says so on a map with more).
    """

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        league = self.league
        maps = RescueMap.objects.filter(stage=stage)
        picked = [v for v in request.GET.getlist("maps") if v.isascii() and v.isdecimal()]
        maps = maps.filter(pk__in=picked) if picked else maps.filter(is_finished=True)
        maps = sorted(maps, key=natural_name_key)
        if not maps:
            raise Http404
        paper = request.GET.get("paper", "a4")
        if paper not in maps_pdf.PAPERS:
            raise Http404("Unknown paper.")
        maze = _is_maze_stage(stage)
        renderer = render_maze_map_png if maze else render_line_map_png
        pitch = MAZE_PITCH_PX if maze else LINE_PITCH_PX
        identity = f"{stage.league.tournament.name} \u00b7 {stage.league.name} \u00b7 {stage.name}"
        pages = []
        for map_ in maps:
            document = map_model.load(map_)
            tiles = (document["size"]["width"] * 300, document["size"]["length"] * 300)
            detail = maps_pdf.detail_for(maps_pdf.fit(*tiles, paper).tile_mm)
            notes = [
                "" if map_.is_finished else "Draft",
                "Ground floor only" if document["size"]["floors"] > 1 else "",
            ]
            pages.append(
                maps_pdf.Page(
                    image=renderer(document, detail=detail),
                    pitch_px=pitch * detail,
                    title=map_.name,
                    subtitle=identity,
                    note=" \u00b7 ".join(n for n in notes if n),
                )
            )
        response = HttpResponse(maps_pdf.render(pages, paper), content_type="application/pdf")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{league.abbrev}-{stage.name}-maps.pdf"
        )
        return response


class RescueMapTargetsPdfView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Download the map's cognitive targets, each printed 5 cm across with its state under it."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        from rescue.maps import targets_pdf

        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        response = HttpResponse(
            targets_pdf.render(targets_pdf.targets_of(map_model.load(map_))),
            content_type="application/pdf",
        )
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{map_.name}-cognitive-targets.pdf"
        )
        return response
