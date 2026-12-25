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
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import FormView, TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.web.responses import attachment
from core.web.saved_filters import ONCE_PARAM, filter_bar_context, resolve_filters
from rescue.constants import RESCUE_STAGE_TYPE_LINE
from rescue.maps.tile_library import drawing, sets, stage_tiles, tile_set_pdf
from rescue.maps.tile_library.library import LIBRARY
from rescue.maps.tile_library.views import (
    KINDS,
    DesignFormPage,
    TileListActions,
    filter_spec,
    preview_response,
    preview_svg,
    shown_designs,
)
from rescue.models import RescueTileDesign
from rescue.rules.models import RescueStageRules
from rescue.views.base import RescueMapPage


class LineStageMixin(CapabilityRequiredMixin, RescueMapPage):
    """A Line stage's pages, for whoever may configure its league."""

    required_caps = Cap.LEAGUE_CONFIGURE
    stage_types = frozenset({RESCUE_STAGE_TYPE_LINE})


class StageTilesMixin(TournamentLockedPostMixin, LineStageMixin):
    """The pages of one map's stage tile set: the tab bar names the map the person came from."""

    def page_url(self, name="rescue:map_tiles", **extra) -> str:
        return self.map_url(name, **extra)

    def frame(self) -> dict:
        return {
            "map": self.map_row,
            "base_template": "tournament/_base_tournament.html",
            "builder_tabs": stage_tiles.builder_tabs(self.stage, self.map_row, "tiles"),
        }


def _picked(labels) -> str:
    return ", ".join(labels or ()) or "every label"


class StageTilesView(StageTilesMixin, TileListActions, TemplateView):
    """The stage's tiles with the filter bar, the library update and the bulk bar."""

    template_name = "rescue/stage_tiles.html"

    def action_args(self, request) -> tuple:
        _ = self.map_row  # a map of another stage or sport is a 404 whatever the action
        return ()

    def spec_and_state(self):
        stage = self.stage
        start = stage_tiles.stage_label(stage)
        # the stage's labels, the library's, and the one it loaded its tiles with
        known = {
            n: n
            for n in dict.fromkeys(
                [
                    *stage_tiles.labels_of(LIBRARY.rows(stage)),
                    *stage_tiles.labels_of(LIBRARY.rows()),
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
        stage = self.stage
        spec, state, known = self.spec_and_state()
        everything = LIBRARY.rows(stage)
        shown = shown_designs(everything, state.values).select_related("source")
        plan = LIBRARY.plan(stage, shown_designs(LIBRARY.rows(), state.values))
        names = {c["id"]: c["name"] for c in stage_tiles.link_inputs(stage)}

        def link_text(links):
            return [
                (names.get(k["input"]) or sets.input_name(k["input"]), k["count"]) for k in links
            ]

        rows = []
        for d in shown:
            newer = LIBRARY.newer(d)
            rows.append(
                {
                    "design": d,
                    "svg": preview_svg(d),
                    "links": link_text(d.links),
                    "lost": link_text(d.lost_links),
                    "newer": newer,
                    "can_update": bool(d.source and (d.edited or newer)),
                    "edit_url": self.page_url("rescue:map_tile_edit", tile=d.pk),
                }
            )
        link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
        return super().get_context_data(
            **kwargs,
            **self.frame(),
            rows=rows,
            kind_choices=list(KINDS.items()),
            label_choices=list(known.items()),
            start_label=stage_tiles.stage_label(stage),
            plan=plan,
            plan_text=plan.text(_picked(state.values.get("label"))),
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
                choices=(("kind", "Kind", KINDS), ("label", "Label", known)),
            ),
        )

    def tiles(self):
        return LIBRARY.rows(self.stage).select_related("source", "stage")

    def back(self):
        return redirect(self.request.get_full_path())

    def do_update_all(self, request):
        labels = [v for v in request.POST.getlist("label") if v]
        kinds = [v for v in request.POST.getlist("kind") if v in KINDS]
        shown = shown_designs(LIBRARY.rows(), {"label": labels, "kind": kinds})
        plan = LIBRARY.plan(self.stage, shown)
        if plan:
            done = LIBRARY.apply(self.stage, plan, f" ({_picked(labels)})")
            relink = " Tiles that lost links ask to be relinked." if "lost" in done else ""
            messages.success(
                request,
                f"Updated from the site library: {done} Saved maps were not changed.{relink}",
            )
        else:
            messages.info(request, plan.text(_picked(labels)))
        return self.back()

    def picked(self, request) -> list[RescueTileDesign]:
        """The posted tiles; a message when there are none."""
        tiles = self.ticked(request)
        if not tiles:
            messages.error(request, "Tick the tiles first.")
        return tiles

    def do_delete(self, request):
        if tiles := self.picked(request):
            for tile in tiles:
                tile.delete()
            noun = tiles[0].name if len(tiles) == 1 else f"{len(tiles)} tiles"
            messages.success(
                request,
                f"Deleted {noun}. Saved maps that hold {'it' if len(tiles) == 1 else 'them'} keep "
                "their copy."
                + (" Update from the site library brings it back." if tiles[0].source_id else ""),
            )
        return self.back()

    def do_update(self, request):
        for tile in self.picked(request)[:1]:
            if tile.source is None:
                raise Http404
            LIBRARY.update(tile)
            messages.success(
                request, f"{tile.name} now matches the site library. Saved maps were not changed."
            )
        return self.back()

    def do_copy(self, request):
        for tile in self.picked(request)[:1]:
            made = LIBRARY.duplicate(tile)
            messages.success(request, f"Copied {tile.name} as {made.name}.")
        return self.back()


class StageTileEditView(StageTilesMixin, DesignFormPage, FormView):
    """A tile of the stage, or a new drawing for it."""

    @cached_property
    def design(self):
        stage = self.stage
        if "tile" in self.kwargs:
            return get_object_or_404(LIBRARY.rows(stage), pk=self.kwargs["tile"])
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
        self.stage  # noqa: B018 - 404 for a stage that is not a Line stage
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
        shown = shown_designs(LIBRARY.rows(self.stage), state.values)
        name = layout.file_name(f"line-tiles-{self.stage.pk}")
        return attachment(tile_set_pdf.render(shown, layout), "application/pdf", name)
