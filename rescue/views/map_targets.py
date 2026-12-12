"""The cognitive targets of a Maze map as a printable PDF."""

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from rescue.maps import model as map_model
from rescue.maps import targets_pdf
from rescue.maps.rings import rings_state
from rescue.models import RescueMap
from rescue.views.guards import _is_maze_stage, _require_map_stage, _require_rescue_stage
from rescue.views.map_elements import stage_types


def _targets(doc: dict, types: dict) -> list[dict]:
    """One entry for ``targets_pdf.render`` per placement of a type with a rings attribute whose
    rings make a full pattern (the Checks card names the others)."""
    found = []
    for e in map_model.ordered(doc["elements"]):
        element_type = types.get(e["type"]) or {}
        attr = next(
            (a for a in element_type.get("attributes") or [] if a.get("kind") == "rings"), None
        )
        if attr is None:
            continue
        rings = e["attrs"].get(attr["key"])
        state = rings_state(rings, attr["rings"])
        if state is None:
            continue
        x, y, z = e["tile"]
        found.append(
            {
                "rings": rings,
                "state": state.capitalize(),
                "label": e["attrs"].get("name")
                or f"{element_type['name']} @ ({x + 1}, {y + 1}{f', floor {z}' if z else ''})",
            }
        )
    return found


class RescueMapTargetsPdfView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Download the map's cognitive targets, each printed 5 cm across with its state under it."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        if not _is_maze_stage(stage):
            raise Http404("Only Maze maps have cognitive targets.")
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        targets = _targets(map_model.load(map_), stage_types(stage))
        if not targets:
            raise Http404("This map has no cognitive target.")
        response = HttpResponse(targets_pdf.render(targets), content_type="application/pdf")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{map_.name}-cognitive-targets.pdf"
        )
        return response
