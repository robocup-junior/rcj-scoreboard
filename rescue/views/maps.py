"""Rescue map views: list, editor, import/export, Save As, pictures and the PDF of a stage's maps."""

import copy
import json
from contextlib import suppress
from itertools import groupby

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, ProtectedError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.generic import TemplateView, View

from core.activity.audit import import_context
from core.archive import lock_tournament, locks_tournament
from core.mixins import CapabilityRequiredMixin
from core.models import Stage
from core.names import free_name_in, spaced
from core.numbering import natural_name_key
from core.roles import Cap
from core.scopes import tournaments_editable_by
from core.web.responses import attachment
from rescue.constants import RESCUE_APP_LABEL
from rescue.forms import MAP_EDITOR_FORMS, RescueMapCreateForm, RescueMapImportForm
from rescue.map_render import floor_png, render_map, tile_pitch
from rescue.maps import format as map_format
from rescue.maps import maps_pdf
from rescue.maps import model as map_model
from rescue.maps.tile_library import stage_tiles
from rescue.models import MAP_STAGE_TYPES, RescueMap, RescueRun
from rescue.views.base import RescueMapPage, RescueStagePage, stage_url
from rescue.views.map_elements import builder_context, map_cards


def _map_has_locked_runs(map_):
    return map_.runs.filter(status__in=RescueRun.PLAYED_STATUSES).exists()


def _eligible_save_as_stages(user, rescue_type):
    """The stages a "Save As" copy of a ``rescue_type`` map may land in: of the same type, in an open
    tournament the caller may edit, and with no run played yet."""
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


def _document(map_) -> dict:
    """The map's document with the row's name and readiness."""
    return {**map_model.load(map_), "name": map_.name, "finished": map_.is_finished}


class RescueMapListView(CapabilityRequiredMixin, RescueStagePage, TemplateView):
    required_caps = Cap.LEAGUE_CONFIGURE
    stage_types = MAP_STAGE_TYPES
    template_name = "rescue/maps_list.html"

    def get_context_data(self, **kwargs):
        rows = self.stage.rescue_maps.annotate(run_count=Count("runs"))
        maps = sorted(rows.defer("definition", "course_check"), key=natural_name_key)
        kwargs.setdefault("create_form", RescueMapCreateForm(stage=self.stage))
        return super().get_context_data(
            **kwargs,
            maps=maps,
            ready_count=sum(map_.is_finished for map_ in maps),
            paper_choices=[(key, key.upper()) for key in maps_pdf.PAPERS],
        )

    def post(self, request, *args, **kwargs):
        form = RescueMapCreateForm(request.POST, stage=self.stage)
        if form.is_valid():
            return redirect(self.url("rescue:stage_map_editor", map_pk=form.save().pk))
        return self.render_to_response(self.get_context_data(create_form=form), status=400)


class RescueMapDeleteView(CapabilityRequiredMixin, RescueMapPage, View):
    required_caps = Cap.LEAGUE_CONFIGURE

    def post(self, request, *args, **kwargs):
        if _map_has_locked_runs(self.map_row):
            messages.error(request, "Maps cannot be deleted after a run has started.")
        else:
            try:
                self.map_row.delete()
            except ProtectedError:
                messages.error(request, "Maps used by a run cannot be deleted.")
            else:
                messages.success(request, "Map deleted.")
        return redirect(self.url("rescue:stage_maps"))


class RescueMapEditorView(CapabilityRequiredMixin, RescueMapPage, View):
    """The map builder, Line or Maze after the stage's type."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        return self._page(self.map_row, self._form(instance=self.map_row))

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "elements_preview":
            # The builder's cards for the definition on screen: nothing is stored, so nothing is
            # locked (the builder asks after every edit).
            self.map_row  # noqa: B018 - 404 for a map that is not this stage's
            return self._elements_cards(request)
        return self._save(request)

    @locks_tournament
    def _save(self, request):
        map_ = self.lock_map()
        back_to_editor = redirect(self.map_url("rescue:stage_map_editor"))
        if _map_has_locked_runs(map_):
            if request.POST.get("action") == "duplicate":  # the saved map, never what is on screen
                return self._duplicate(request, map_)
            messages.error(request, "Maps cannot be edited after a run has started.")
            return back_to_editor
        form = self._form(request.POST, instance=map_)
        if form.is_valid():
            if request.POST.get("action") == "duplicate":
                return self._duplicate(request, form.save(commit=False))
            form.save()
            messages.success(request, "Map saved.")
            return back_to_editor
        return self._page(map_, form, status=form.invalid_status)

    def _duplicate(self, request, source):
        """A new map from ``source`` (the form's unsaved edits, or the saved map when it is locked)."""
        source.pk = None
        source.stage = self.stage
        source.name = free_name_in(self.stage.rescue_maps.all(), f"{source.name} copy", spaced)
        source.is_finished, source.course_check = False, {}  # a copy is checked on its own
        source.save()
        messages.success(request, "Map duplicated.")
        return redirect(self.url("rescue:stage_map_editor", map_pk=source.pk))

    def _elements_cards(self, request):
        raw = request.POST.get("definition_json") or ""
        try:
            cards = map_cards(self.stage, map_format.read(json.loads(raw)))
        except map_format.MapFormatError as exc:
            return HttpResponse(str(exc), status=400)
        except ValueError, TypeError, ValidationError:
            return HttpResponse("The map on screen could not be read.", status=400)
        return render(request, "rescue/_map_elements_cards.html", {"cards": cards})

    def _form(self, *args, **kwargs):
        return MAP_EDITOR_FORMS[self.stage.stage_type](*args, **kwargs)

    def _page(self, map_, form, status=200):
        stage, user = self.stage, self.request.user
        caps = self.staff.caps(self.league)
        save_as = (
            _eligible_save_as_stages(user, stage.stage_type)
            if Cap.TOURNAMENT_MAPS_COPY in caps
            else Stage.objects.none()
        )
        locked = _map_has_locked_runs(map_)
        document = _document(map_)
        # A stale form stops before its league-specific clean() runs. Only give
        # the builder a draft that passes the same document check as an import.
        if form.is_bound and (draft := form.cleaned_data.get("definition_json")):
            with suppress(map_format.MapFormatError):
                document = map_format.read({**draft, "league": stage.stage_type})
        context = self.page_context(
            map=map_,
            builder_title=stage_tiles.builder_title(stage, map_),
            form=form,
            locked=locked,
            **builder_context(stage, document, map_row=map_, locked=locked, user=user),
            import_form=RescueMapImportForm(instance=map_),
            caps=caps,
            save_as_stages=save_as,
            # The Save As target pick list: the stages under their tournament.
            save_as_choices=[
                (tournament.name, [(s.pk, f"{s.league.abbrev} / {s.name}") for s in stages])
                for tournament, stages in groupby(save_as, key=lambda s: s.league.tournament)
            ],
        )
        return render(self.request, "rescue/map_editor.html", context, status=status)


class RescueMapExportView(CapabilityRequiredMixin, RescueMapPage, View):
    """Download a map as a map file (``rcj-rescue-map``, the format the Import button reads)."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        return attachment(
            map_format.export(_document(self.map_row)),
            "application/json",
            f"{self.map_row.name}.json",
        )


class RescueMapPngView(CapabilityRequiredMixin, RescueMapPage, View):
    """The saved map as a PNG, one floor (``?floor=0``, counted from 0): what the page's PNG button
    downloads. Drawn on the server from the document (:mod:`rescue.map_render`)."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        document = map_model.load(self.map_row)
        try:
            floor = int(request.GET.get("floor", 0))
        except ValueError:
            raise Http404 from None
        if not 0 <= floor < document["size"]["floors"]:
            raise Http404("This map has no such floor.")
        return attachment(
            floor_png(document, floor), "image/png", f"{self.map_row.name}-floor-{floor + 1}.png"
        )


class RescueMapImportView(CapabilityRequiredMixin, RescueMapPage, View):
    """Import a map file into an existing map row of the same league."""

    required_caps = Cap.LEAGUE_CONFIGURE

    @locks_tournament
    def post(self, request, *args, **kwargs):
        map_ = self.lock_map()
        editor_url = self.map_url("rescue:stage_map_editor")
        if _map_has_locked_runs(map_):
            messages.error(request, "Maps cannot be imported after a run has started.")
            return redirect(editor_url)
        form = RescueMapImportForm(request.POST, request.FILES, instance=map_)
        if form.is_valid():
            self._import(request, map_, form.cleaned_data["file"])
        elif form.stale:
            settings = (
                {"File to import": request.FILES["file"].name} if "file" in request.FILES else {}
            )
            return render(
                request,
                "crud/conflict.html",
                {
                    "error": " ".join(form.non_field_errors()),
                    "settings": settings,
                    "latest_url": editor_url,
                },
                status=409,
            )
        else:
            messages.error(
                request, f"Could not import that file. {' '.join(form.errors.get('file', []))}"
            )
        return redirect(editor_url)

    def _import(self, request, map_, document):
        max_length = RescueMap._meta.get_field("name").max_length
        imported_name = document["name"][:max_length].strip() or map_.name
        if imported_name != map_.name:
            others = self.stage.rescue_maps.exclude(pk=map_.pk)
            unique_name = free_name_in(others, imported_name, spaced)
            if unique_name != imported_name:
                messages.info(
                    request,
                    f'A map named "{imported_name}" already exists in this stage; '
                    f'imported as "{unique_name}".',
                )
            imported_name = unique_name
        size = document["size"]
        map_.name = imported_name
        map_.width, map_.length, map_.height = size["width"], size["length"], size["floors"]
        if document["league"] == "line":
            map_.live_victims, map_.dead_victims = (
                document["victims"][k] for k in ("live", "dead")
            )
        map_.definition = {**document, "finished": False}  # ready comes from the check
        try:
            with import_context("rescue_map_json"), transaction.atomic():
                map_.save()
        except IntegrityError:
            messages.error(request, f'A map named "{imported_name}" already exists in this stage.')
        else:
            messages.success(request, "Map imported.")


class RescueMapSaveAsView(CapabilityRequiredMixin, RescueMapPage, View):
    """ "Save As": a copy of the map as a new row, in this or another stage of the same type
    (``_eligible_save_as_stages``).

    Gated by ``Cap.TOURNAMENT_MAPS_COPY`` on the *source* tournament. The *target* tournament needs
    its own edit-rights check: a host of tournament A must not be able to drop maps into
    tournament B.
    """

    required_caps = Cap.TOURNAMENT_MAPS_COPY

    def post(self, request, *args, **kwargs):
        map_ = self.map_row
        back_to_editor = redirect(self.map_url("rescue:stage_map_editor"))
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
        with transaction.atomic():
            # the lock holds an archive of the target off until the copy is in; the check below
            # refuses one that is archived already
            lock_tournament(target_stage.league.tournament_id, refuse_archived=False)
            if (
                not _eligible_save_as_stages(request.user, self.stage.stage_type)
                .filter(pk=target_stage.pk)
                .exists()
            ):
                messages.error(
                    request,
                    "That stage can't receive a copy right now (wrong map type, an archived "
                    "tournament, or it already has runs).",
                )
                return back_to_editor
            new_map = RescueMap.objects.create(
                stage=target_stage,
                name=free_name_in(target_stage.rescue_maps.all(), new_name, spaced),
                width=map_.width,
                length=map_.length,
                height=map_.height,
                live_victims=map_.live_victims,
                dead_victims=map_.dead_victims,
                definition=copy.deepcopy(map_.definition),
            )
        messages.success(request, f'Saved a copy as "{new_map.name}" in {target_stage}.')
        return redirect(stage_url("rescue:stage_map_editor", target_stage, map_pk=new_map.pk))


class RescueStageMapsPdfView(CapabilityRequiredMixin, RescueStagePage, View):
    """The maps of the stage as one PDF to print, one map to a page (:mod:`rescue.maps.maps_pdf`: A4 or
    ``?paper=a3``, the orientation and a whole 1:n scale chosen per map, a header and a footer with the
    scale and a scale bar).

    ``?maps=<id>`` (repeat it) prints just those maps of the stage, drafts included, in the list's
    order; with none, the finished maps, so a printed stack never carries an unfinished map unasked.
    Only floor 0 is drawn (the footer says so on a map with more).
    """

    required_caps = Cap.LEAGUE_CONFIGURE
    stage_types = MAP_STAGE_TYPES

    def get(self, request, *args, **kwargs):
        maps = self.stage.rescue_maps.all()
        picked = [v for v in request.GET.getlist("maps") if v.isascii() and v.isdecimal()]
        maps = maps.filter(pk__in=picked) if picked else maps.filter(is_finished=True)
        maps = sorted(maps, key=natural_name_key)
        if not maps:
            raise Http404
        paper = request.GET.get("paper", "a4")
        if paper not in maps_pdf.PAPERS:
            raise Http404("Unknown paper.")
        identity = f"{self.tournament.name} \u00b7 {self.league.name} \u00b7 {self.stage.name}"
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
                    image=render_map(document, detail=detail),
                    pitch_px=tile_pitch(document) * detail,
                    title=map_.name,
                    subtitle=identity,
                    note=" \u00b7 ".join(n for n in notes if n),
                )
            )
        return attachment(
            maps_pdf.render(pages, paper),
            "application/pdf",
            f"{self.league.abbrev}-{self.stage.name}-maps.pdf",
        )
