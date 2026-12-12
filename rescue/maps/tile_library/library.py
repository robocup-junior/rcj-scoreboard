"""The site library of Line tile designs: the bundled committee tiles, checks, copies.

Like the rule set library (:mod:`rescue.rules.library`): a bundled file loaded by name, never
touching a design an admin made. A bundled design is read only except its tags (the rule sets it
belongs to) and attributes; reloading restores its picture, attributes and paths but keeps its tags.
"""

import json
import re
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction

from core.web.library_copy import library_copy_name
from rescue.maps.tile_library import drawing, sets
from rescue.models import RescueTileDesign
from rescue.rules import library as rule_library
from rescue.rules.models import RescueRuleSet

BUNDLED = Path(__file__).with_name("rcj-line-tiles.json")
PICTURES = "images/rescue/line/tiles/"
PICTURE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.png$")
#: A graphics, count or flag element type is a tile attribute.
ATTRIBUTE_KINDS = ("graphics", "count", "flag")


def bundled_names() -> list[str]:
    """The names of the bundled designs: a design an admin names must not take one."""
    return [e["name"] for e in json.loads(BUNDLED.read_text(encoding="utf-8"))["tiles"]]


def check(design: RescueTileDesign) -> None:
    """Raise ``ValidationError`` when ``design`` is not a picture design with a picture or a drawing
    design with a valid drawing, or its attributes are not whole numbers."""
    try:
        design.attrs = sets.canonical_attrs(design.attrs)
        if design.kind == RescueTileDesign.Kind.IMAGE:
            if not PICTURE_NAME.match(design.image):
                raise ValidationError("A picture design names a .png file of the tile pictures.")
        elif design.kind == RescueTileDesign.Kind.DRAWING:
            design.image = ""
            design.drawing = drawing.canonicalize(design.drawing)
    except (sets.AttrsError, drawing.DrawingError) as error:
        raise ValidationError(str(error)) from error


def library_rule_sets():
    """The library Line rule sets a design can be tagged with."""
    return rule_library.library_rows().filter(league_type=RescueRuleSet.League.LINE)


def attribute_choices() -> list[dict]:
    """The attributes a design may carry: the graphics, count and flag types of the tile place that
    a rule input scores, across the library Line rule sets, as ``{"id", "name", "flag"}`` in first
    seen order. Read from each rule set's effective layout, so a rule set that adds a tile-level
    element adds a choice with no code."""
    found: dict[str, dict] = {}
    for rule_set in library_rule_sets():
        for type_id, t in sets.scoring_types(rule_set.effective_layout()).items():
            kind = (t.get("store") or {}).get("kind")
            if kind in ATTRIBUTE_KINDS and t.get("place", "tile") == "tile":
                found.setdefault(
                    type_id, {"id": type_id, "name": t["name"], "flag": kind == "flag"}
                )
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
        fields = {
            "kind": RescueTileDesign.Kind.IMAGE,
            "image": entry["image"],
            "attrs": entry["attrs"],
            "paths": entry["paths"],
            "drawing": {},
            "builtin": True,
        }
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
    """A new drawing design "Copy of <name>" with the attributes and tags of ``design`` and its
    strokes; a picture cannot become strokes, so a copy of a picture design starts blank."""
    is_drawing = design.kind == RescueTileDesign.Kind.DRAWING
    copy = RescueTileDesign.objects.create(
        name=library_copy_name(
            RescueTileDesign.objects.values_list("name", flat=True),
            design.name,
            RescueTileDesign._meta.get_field("name").max_length,
        ),
        kind=RescueTileDesign.Kind.DRAWING,
        drawing=design.drawing if is_drawing else drawing.EMPTY,
        attrs=design.attrs,
        paths=design.paths if is_drawing else {},
    )
    copy.rule_sets.set(design.rule_sets.all())
    return copy
