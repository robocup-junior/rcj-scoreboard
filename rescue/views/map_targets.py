"""The cognitive targets of a Maze map as a printable PDF."""

from django.views.generic import View

from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.web.responses import attachment
from rescue.maps import model as map_model
from rescue.maps import targets_pdf
from rescue.maps.elements import tile_label
from rescue.maps.rings import rings_state
from rescue.views.base import RescueMapPage


def targets_of(doc: dict) -> list[dict]:
    """One entry for ``targets_pdf.render`` per placement of a type with a rings field whose
    rings make a full pattern (the Checks card names the others)."""
    found = []
    types = map_model.types(doc)
    for e in map_model.ordered(doc["elements"]):
        element_type = types[e["type"]]
        attr = next((f for f in element_type["fields"] if f["kind"] == "rings"), None)
        if attr is None:
            continue
        rings = e["attrs"].get(attr["key"])
        state = rings_state(rings, attr["rings"])
        if state is None:
            continue
        found.append(
            {
                "rings": rings,
                "state": state.capitalize(),
                "label": e["attrs"].get("name")
                or f"{element_type['name']} @ {tile_label(*e['tile'])}",
            }
        )
    return found


class RescueMapTargetsPdfView(CapabilityRequiredMixin, RescueMapPage, View):
    """Download the map's cognitive targets, each printed 5 cm across with its state under it. A map
    with none (a Line map has none) gets the one empty page, so the route answers the same way for
    every map of the stage."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        return attachment(
            targets_pdf.render(targets_of(map_model.load(self.map_row))),
            "application/pdf",
            f"{self.map_row.name}-cognitive-targets.pdf",
        )
