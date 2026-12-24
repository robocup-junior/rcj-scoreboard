"""The cognitive targets of a Maze map as a printable PDF."""

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from rescue.elements import options as element_options
from rescue.maps import model as map_model
from rescue.maps import targets_pdf
from rescue.maps.rings import rings_state
from rescue.models import RescueMap
from rescue.views.guards import _require_map_stage, _require_rescue_stage


def targets_of(doc: dict) -> list[dict]:
    """One entry for ``targets_pdf.render`` per cognitive target (a placement whose option has
    rings) with a full pattern (the Checks card names the others)."""
    found = []
    types = map_model.types(doc)
    for e in map_model.ordered(doc["elements"]):
        element_type = types[e["type"]]
        ring = element_options.ring_rule(element_type)
        if ring is None or not element_options.has_rings(
            element_options.option_of(element_type, e)
        ):
            continue
        rings = e["attrs"].get(ring[0])
        state = rings_state(rings, ring[1])
        if state is None:
            continue
        x, y, z = e["tile"]
        found.append(
            {
                "rings": rings,
                "state": state or "No option",
                "label": e["attrs"].get("name")
                or f"{element_type['name']} @ ({x + 1}, {y + 1}{f', floor {z}' if z else ''})",
            }
        )
    return found


class RescueMapTargetsPdfView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Download the map's cognitive targets, each printed 5 cm across with its state under it. A map
    with none (a Line map has none) gets the one empty page, so the route answers the same way for
    every map of the stage."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        map_ = get_object_or_404(RescueMap, pk=kwargs["map_pk"], stage=stage)
        response = HttpResponse(
            targets_pdf.render(targets_of(map_model.load(map_))), content_type="application/pdf"
        )
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=f"{map_.name}-cognitive-targets.pdf"
        )
        return response
