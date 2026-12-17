"""The site library of Line tile designs: the bundled committee tiles, checks, copies.

Like the rule set library (:mod:`rescue.rules.library`): a bundled file loaded, never touching a design
an admin made. A bundled tile has a stable ``id`` and a ``version`` in the file (D91; the converter
the conversion script in git history (commit da71a4ebe) keeps them), and the row it becomes remembers them
(``bundled_id``, ``bundled_version``) with a hash of the content it was loaded with
(``bundled_hash``). Nothing looks a tile up by name: names are the admin's to change.

:func:`load_bundled` adds the tiles the library lacks and updates the ones the file ships a newer version
of, **unless the admin edited them** (the row's content no longer hashes to what was loaded): an edited
tile is kept as it is. Tags (the rule sets a tile belongs to) are never part of that content and never
reset.

A file entry with ``shapes`` is a drawing (the picture it was traced from stays as ``image``, with its
``paths`` and the measured ``iou``, as the record of the conversion by the script in git history (commit da71a4ebe));
an entry without is a picture.
"""

import hashlib
import json
import re
from dataclasses import dataclass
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
#: What "edited" looks at: the fields the editor changes (never the tags, never what is derived).
CONTENT = ("name", "kind", "role", "image", "shapes", "links", "paths")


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


def content_hash(content: dict) -> str:
    """The hash of a tile's content (:data:`CONTENT`), the same for a shipped entry and a row that
    holds it: shapes and links are canonicalized first, so saving a tile unchanged in the editor does
    not make it "edited"."""
    drawn = content["kind"] == RescueTileDesign.Kind.DRAWING
    canonical = {
        **{f: content[f] for f in CONTENT},
        "shapes": drawing.canonical_shapes(content["shapes"]) if drawn else [],
        "links": sets.canonical_links(content["links"]),
        "paths": {} if drawn else content["paths"],
        "image": "" if drawn else content["image"],
    }
    return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()


def is_edited(design: RescueTileDesign) -> bool:
    """Whether an admin changed a bundled tile since it was loaded."""
    return bool(design.bundled_id) and content_hash(vars(design)) != design.bundled_hash


@dataclass
class Loaded:
    """What :func:`load_bundled` did, in tiles: ``added`` and ``updated`` were written;
    ``kept_edited`` have a newer shipped version but were edited by an admin, so they stay as they
    are; ``unchanged`` need nothing."""

    added: int = 0
    updated: int = 0
    kept_edited: int = 0
    unchanged: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.kept_edited)

    def message(self) -> str:
        if not self.changed:
            return "The bundled tiles are already loaded."
        kept = f"; {self.kept_edited} you edited were kept" if self.kept_edited else ""
        return f"Added {self.added}, updated {self.updated}{kept}."


def _unique_name(name: str, taken: set[str]) -> str:
    """``name``, or ``name (2)``, ``name (3)`` ... when an admin's tile already has it."""
    limit = RescueTileDesign._meta.get_field("name").max_length
    found, n = name, 1
    while found.lower() in taken:
        n += 1
        found = f"{name[: limit - 6]} ({n})"
    return found


@transaction.atomic
def load_bundled() -> Loaded:
    """Add the bundled designs the library lacks (tagged with the bundled Line rule sets, loading
    those first if the library lacks them) and update the ones the file ships a newer version of; a
    design an admin edited is kept as it is. Matched by the shipped ``id``, never by name."""
    data = json.loads(BUNDLED.read_text(encoding="utf-8"))
    rows = {r.bundled_id: r for r in RescueTileDesign.objects.exclude(bundled_id="")}
    names = {n.lower() for n in RescueTileDesign.objects.values_list("name", flat=True)}
    rule_sets = None
    result = Loaded()
    for entry in data["tiles"]:
        drawn = "shapes" in entry
        fields = {
            "name": entry["name"],
            "kind": RescueTileDesign.Kind.DRAWING if drawn else RescueTileDesign.Kind.PICTURE,
            "role": entry.get("role", RescueTileDesign.Role.NORMAL),
            "image": "" if drawn else entry["image"],
            "links": entry["links"],
            "paths": {} if drawn else entry["paths"],
            "shapes": drawing.canonical_shapes(entry["shapes"]) if drawn else [],
        }
        row = rows.get(entry["id"])
        if row is not None and row.bundled_version >= entry["version"]:
            result.unchanged += 1
            continue
        if row is not None and is_edited(row):
            result.kept_edited += 1
            continue
        if row is None:
            row = RescueTileDesign(bundled_id=entry["id"])
        else:
            names.discard(row.name.lower())
        fields["name"] = _unique_name(fields["name"], names)
        names.add(fields["name"].lower())
        for f, v in fields.items():
            setattr(row, f, v)
        row.edges = connections.design_edges(fields)
        row.bundled_version = entry["version"]
        row.bundled_hash = content_hash(fields)
        created = row.pk is None
        row.save()
        if created:
            if rule_sets is None:
                rule_sets = _bundled_rule_sets(data["rule_sets"])
            row.rule_sets.set(rule_sets)
            result.added += 1
        else:
            result.updated += 1
    return result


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
