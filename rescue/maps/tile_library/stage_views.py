"""The Tile set tab of the Line map builder: a stage's own tiles, for whoever may configure the league.

The list, the tile form and the drawing preview are the site library's (``views``), on the stage's
tiles; "Update from the site library" brings in the library's tiles of the labels and kinds filtered.
Every edit of a tile is logged on the tournament's Activity page; loading or updating many at once
writes one summary entry (:mod:`rescue.maps.tile_library.stage_tiles`).
"""

from __future__ import annotations

from functools import cached_property
from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext
from django.views import View
from django.views.generic import FormView, TemplateView

from core.mixins import CapabilityRequiredMixin, StageScopedMixin, TournamentLockedPostMixin
from core.roles import Cap
from core.web.library_copy import update_plan_text
from core.web.saved_filters import ONCE_PARAM, filter_bar_context, resolve_filters
from rescue.constants import RESCUE_STAGE_TYPE_LINE
from rescue.maps.tile_library import drawing, library, sets, stage_tiles, tile_set_pdf
from rescue.maps.tile_library.views import (
    KINDS,
    DesignFormPage,
    filter_spec,
    preview_response,
    preview_svg,
    relabel_response,
    shown_designs,
)
from rescue.models import RescueMap, RescueTileDesign
from rescue.rules.models import RescueStageRules
from rescue.views.guards import _require_rescue_stage


class LineStageMixin(CapabilityRequiredMixin, StageScopedMixin):
    """A Line stage's pages, for whoever may configure its league."""

    required_caps = Cap.LEAGUE_CONFIGURE

    @cached_property
    def line_stage(self):
        stage = _require_rescue_stage(self.stage)
        if stage.stage_type != RESCUE_STAGE_TYPE_LINE:
            raise Http404
        return stage


class StageTilesMixin(TournamentLockedPostMixin, LineStageMixin):
    """The pages of one map's stage tile set: the tab bar names the map the person came from."""

    @cached_property
    def map_row(self):
        return get_object_or_404(RescueMap, pk=self.kwargs["map_pk"], stage=self.line_stage)

    def page_url(self, name="rescue:map_tiles", **extra) -> str:
        stage = self.line_stage
        kwargs = {
            "slug": self.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": self.map_row.pk,
        }
        return reverse(name, kwargs={**kwargs, **extra})

    def frame(self) -> dict:
        return {
            "tournament": self.tournament,
            "league": self.line_stage.league,
            "stage": self.line_stage,
            "map": self.map_row,
            "base_template": "tournament/_base_tournament.html",
            "builder_tabs": stage_tiles.builder_tabs(self.line_stage, self.map_row, "tiles"),
        }


class StageTilesView(StageTilesMixin, TemplateView):
    """The stage's tiles with the filter bar, the library update and the bulk bar."""

    template_name = "rescue/stage_tiles.html"

    def spec_and_state(self):
        stage = self.line_stage
        start = stage_tiles.stage_label(stage)
        # the stage's labels, the library's, and the one it loaded its tiles with
        known = {
            n: n
            for n in dict.fromkeys(
                [
                    *stage_tiles.labels_of(stage_tiles.rows(stage)),
                    *stage_tiles.labels_of(library.library_rows()),
                    *([start] if start else []),
                ]
            )
        }
        spec = filter_spec(f"rescue_stage_tiles_{stage.pk}", known)
        state = resolve_filters(self.request, self.tournament, spec)
        asked = any(name in self.request.GET for name in (*spec.fields, spec.clear_param))
        if start and not asked and not state.restored:
            state.values = {"label": [start]}  # the label the stage loaded its tiles with
            state.raw = {"label": start}
        return spec, state, known

    def get_context_data(self, **kwargs):
        stage = self.line_stage
        spec, state, known = self.spec_and_state()
        everything = stage_tiles.rows(stage)
        shown = shown_designs(everything, state.values).select_related("source")
        found = stage_tiles.plan(stage, state.values.get("label"), state.values.get("kind"))
        names = {c["id"]: c["name"] for c in stage_tiles.link_inputs(stage)}

        def link_text(links):
            return [
                (names.get(k["input"]) or sets.input_name(k["input"]), k["count"]) for k in links
            ]

        def lost_text(links):
            return ", ".join(
                name if count == 1 else f"{name} \u00d7 {count}" for name, count in link_text(links)
            )

        rows = []
        for d in shown:
            newer = bool(d.source and library.content_hash(vars(d.source)) != d.source_hash)
            rows.append(
                {
                    "design": d,
                    "svg": preview_svg(d),
                    "links": link_text(d.links),
                    "lost": bool(d.lost_links),
                    "lost_text": lost_text(d.lost_links),
                    "newer": newer,
                    "can_update": bool(d.source and (d.edited or newer)),
                    "edit_url": self.page_url("rescue:map_tile_edit", tile=d.pk),
                }
            )
        link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
        filter_text = ", ".join(state.values.get("label", [])) or _("every label")
        return super().get_context_data(
            **kwargs,
            **self.frame(),
            rows=rows,
            kind_choices=list(KINDS.items()),
            label_choices=list(known.items()),
            start_label=stage_tiles.stage_label(stage),
            plan=found,
            plan_text=update_plan_text(found.add, found.refresh, found.kept, "tile", filter_text),
            filter_raw=state.raw,
            relink=sum(1 for r in rows if r["lost"]),
            rules_name=link.rule_set.name if link else "",
            new_url=self.page_url("rescue:map_tile_new"),
            pdf_url=f"{self.page_url('rescue:map_tiles_pdf')}?"
            # every field is named, so an emptied one is not read as "not asked" (the start label)
            + urlencode({**dict.fromkeys(spec.fields, ""), **state.raw, ONCE_PARAM: 1}),
            export_options=tile_set_pdf.options(len(rows), f"line-tiles-{stage.pk}"),
            export_count=len(rows),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="tile",
                choices=(("kind", _("Kind"), KINDS), ("label", pgettext("tile", "Label"), known)),
            ),
        )

    def locked_post(self, request, *args, **kwargs):
        stage = self.line_stage
        back = redirect(request.get_full_path())
        action = request.POST.get("action")
        ids = [int(v) for v in request.POST.getlist("tiles") if v.isdigit()]
        mine = stage_tiles.rows(stage)
        if action == "update_all":
            labels = [v for v in request.POST.getlist("label") if v]
            kinds = [v for v in request.POST.getlist("kind") if v in KINDS]
            found = stage_tiles.plan(stage, labels, kinds)
            if not found.changes:
                messages.info(
                    request,
                    update_plan_text(
                        found.add,
                        found.refresh,
                        found.kept,
                        "tile",
                        ", ".join(labels) or _("every label"),
                    ),
                )
            else:
                done = stage_tiles.apply(
                    stage,
                    found,
                    ", ".join(labels) or "every label",  # not translated: for the log
                    actor=request.user,
                )
                text = _(
                    "Updated from the site library: %(changes)s Saved maps were not changed."
                ) % {"changes": done}
                if found.lost:
                    text += " " + _("Tiles that lost links ask to be relinked.")
                messages.success(request, text)
            return back
        if action in ("label_add", "label_remove"):
            return relabel_response(
                request, list(mine.filter(pk__in=ids)), redirect_to=request.get_full_path()
            )
        if action not in ("update", "copy", "delete"):
            return HttpResponseBadRequest("Unknown action.")  # not translated
        tiles = list(mine.filter(pk__in=ids).select_related("source", "stage"))
        if not tiles:
            messages.error(request, _("Tick the tiles first."))
            return back
        if action == "delete":
            for tile in tiles:
                tile.delete()
            if len(tiles) == 1:
                text = _("Deleted %(name)s. Saved maps that hold it keep their copy.") % {
                    "name": tiles[0].name
                }
            else:
                text = ngettext(
                    "Deleted %(count)s tile. Saved maps that hold it keep their copy.",
                    "Deleted %(count)s tiles. Saved maps that hold them keep their copy.",
                    len(tiles),
                ) % {"count": len(tiles)}
            if tiles[0].source_id:
                text += " " + _("Update from the site library brings it back.")
            messages.success(request, text)
            return back
        tile = tiles[0]
        if action == "update":
            if tile.source is None:
                raise Http404
            stage_tiles.update_one(tile)
            messages.success(
                request,
                _("%(name)s now matches the site library. Saved maps were not changed.")
                % {"name": tile.name},
            )
        else:
            made = library.copy_of(tile, mine, stage=stage)
            messages.success(
                request,
                _("Copied %(name)s as %(copy)s.") % {"name": tile.name, "copy": made.name},
            )
        return back


class StageTileEditView(StageTilesMixin, DesignFormPage, FormView):
    """A tile of the stage, or a new drawing for it."""

    @cached_property
    def design(self):
        stage = self.line_stage
        if "tile" in self.kwargs:
            return get_object_or_404(stage_tiles.rows(stage), pk=self.kwargs["tile"])
        start = stage_tiles.stage_label(stage)
        return RescueTileDesign(
            stage=stage,
            kind=RescueTileDesign.Kind.DRAWING,
            shapes=drawing.EMPTY,
            labels=[start] if start else [],
        )

    def preview_url(self):
        return self.page_url("rescue:map_tile_preview")

    def back_url(self):
        return self.page_url()

    def frame(self):
        return StageTilesMixin.frame(self)


class StageTilePreviewView(LineStageMixin, View):
    """The editor's live preview of the design in the body (it writes nothing)."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        self.line_stage  # noqa: B018 - 404 for a stage that is not a Line stage
        return preview_response(request)


class StageTilesPdfView(StageTilesView):
    """The tiles the tab shows (same filter) as a PDF to print: ``format`` (``sheet``, ``full`` or
    ``a3``) and, for the overview, its ``scale`` (the number N of 1:N) come with the tab's filter."""

    http_method_names = ["get", "head", "options"]  # not the tab's bulk actions

    def get(self, request, *args, **kwargs):
        self.map_row  # noqa: B018 - 404 for a map that is not this stage's, as the tab does
        try:
            layout = tile_set_pdf.parse(request.GET.get("format"), request.GET.get("scale"))
        except ValueError as error:
            return HttpResponseBadRequest(str(error))
        state = self.spec_and_state()[1]
        shown = shown_designs(stage_tiles.rows(self.line_stage), state.values)
        response = HttpResponse(tile_set_pdf.render(shown, layout), content_type="application/pdf")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=layout.file_name(f"line-tiles-{self.line_stage.pk}")
        )
        return response
