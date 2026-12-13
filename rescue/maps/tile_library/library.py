"""The site library of Line tile designs: the bundled committee tiles, checks, copies.

Like the rule set library (:mod:`rescue.rules.library`): a bundled file loaded by name, never
touching a design an admin made. A bundled design keeps its name; its tags (the rule sets it belongs
to), links and, for a converted tile (D78), its shapes can be edited. Reloading restores what the file
says (picture, role, shapes, links, paths) but keeps the tags: "Reset to the committee's version".

A file entry with ``shapes`` is a drawing (the picture it was traced from stays as ``image``, with its
``paths`` and the measured ``iou``, as the record of the conversion in ``scripts/convert_tile_pictures.py``);
an entry without is a picture.
"""

import json
import re
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction

from core.web.library_copy import library_copy_name
from rescue.maps.tile_library import connections, drawing, sets
from rescue.models import RescueTileDesign
from rescue.rules import library as rule_library
from rescue.rules.models import RescueRuleSet

BUNDLED = Path(__file__).with_name("rcj-line-tiles.json")
PICTURES = "images/rescue/line/tiles/"
PICTURE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.png$")


def bundled_names() -> list[str]:
    """The names of the bundled designs: a design an admin names must not take one."""
    return [e["name"] for e in json.loads(BUNDLED.read_text(encoding="utf-8"))["tiles"]]


def check(design: RescueTileDesign) -> None:
    """Raise ``ValidationError`` when ``design`` is not a picture design with a picture or a drawing
    design with valid shapes, its links are not whole numbers, or the drawing breaks a rule of
    :func:`connections.check_design`. Writes the derived ``edges`` (and, for a drawing, no ``paths``)."""
    try:
        design.links = sets.canonical_links(design.links)
        if design.kind == RescueTileDesign.Kind.PICTURE:
            if not PICTURE_NAME.match(design.image):
                raise ValidationError("A picture design names a .png file of the tile pictures.")
            design.shapes = []
        elif design.kind == RescueTileDesign.Kind.DRAWING:
            design.image = ""
            design.paths = {}
            design.shapes = drawing.canonical_shapes(design.shapes)
            if problems := connections.check_design(design):
                raise ValidationError(problems)
        design.edges = connections.design_edges(design)
    except (sets.LinksError, drawing.DrawingError) as error:
        raise ValidationError(str(error)) from error


def library_rule_sets():
    """The library Line rule sets a design can be tagged with."""
    return rule_library.library_rows().filter(league_type=RescueRuleSet.League.LINE)


def link_choices() -> list[dict]:
    """The inputs a design may link to: the inputs a map enters (ticks, not lists) of the library
    Line rule sets, as ``{"id", "name"}`` in first seen order. Read from each rule set's effective
    layout, so a rule set that adds a ticks input adds a choice with no code."""
    found: dict[str, dict] = {}
    for rule_set in library_rule_sets():
        labels = {n["id"]: n.get("label") or n["id"] for n in rule_set.definition.get("nodes", [])}
        for input_id, entry in rule_set.effective_layout().get("inputs", {}).items():
            if entry.get("enter") == "map" and "rows" not in entry:
                found.setdefault(input_id, {"id": input_id, "name": labels.get(input_id, input_id)})
    return list(found.values())


def _bundled_rule_sets(names) -> list[RescueRuleSet]:
    rows = []
    for name in names:
        row = rule_library.library_rows().filter(name=name).first()
        if row is None:
            rule_library.load_bundled(only=name)
            row = rule_library.library_rows().filter(name=name).first()
        if row is not None:
            rows.append(row)
    return rows


@transaction.atomic
def load_bundled() -> int:
    """Add or restore the bundled designs (matched by name). A new one is tagged with the bundled
    Line rule sets, loading those first if the library lacks them; an existing one keeps its tags.
    Returns how many rows were written."""
    data = json.loads(BUNDLED.read_text(encoding="utf-8"))
    rule_sets = None
    written = 0
    for entry in data["tiles"]:
        drawn = "shapes" in entry
        fields = {
            "kind": RescueTileDesign.Kind.DRAWING if drawn else RescueTileDesign.Kind.PICTURE,
            "role": entry.get("role", RescueTileDesign.Role.NORMAL),
            "image": "" if drawn else entry["image"],
            "links": entry["links"],
            "paths": {} if drawn else entry["paths"],
            "shapes": entry.get("shapes", []),
            "builtin": True,
        }
        fields["edges"] = connections.design_edges(fields)
        row = RescueTileDesign.objects.filter(name=entry["name"]).first()
        if row is None:
            row = RescueTileDesign.objects.create(name=entry["name"], **fields)
            if rule_sets is None:
                rule_sets = _bundled_rule_sets(data["rule_sets"])
            row.rule_sets.set(rule_sets)
            written += 1
        elif any(getattr(row, f) != v for f, v in fields.items()):
            for f, v in fields.items():
                setattr(row, f, v)
            row.save()
            written += 1
    return written


def copy_in_library(design: RescueTileDesign) -> RescueTileDesign:
    """A new drawing design "Copy of <name>" with the links, role, tags and shapes of ``design``; a
    picture cannot become shapes, so a copy of a picture design starts blank."""
    is_drawing = design.kind == RescueTileDesign.Kind.DRAWING
    copy = RescueTileDesign.objects.create(
        name=library_copy_name(
            RescueTileDesign.objects.values_list("name", flat=True),
            design.name,
            RescueTileDesign._meta.get_field("name").max_length,
        ),
        kind=RescueTileDesign.Kind.DRAWING,
        role=design.role if is_drawing else RescueTileDesign.Role.NORMAL,
        shapes=design.shapes if is_drawing else drawing.EMPTY,
        edges=design.edges if is_drawing else [],
        links=design.links,
    )
    copy.rule_sets.set(design.rule_sets.all())
    return copy
