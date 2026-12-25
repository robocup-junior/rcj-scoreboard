"""The library of Line tile designs: the site's, and each Line stage's own copies
(:mod:`rescue.maps.tile_library.stage_tiles`).

A bundled tile has a stable ``id`` and a ``version`` in the file, and the row it becomes remembers
them (``bundled_id``, ``bundled_version``) with a hash of the content it was loaded with
(``bundled_hash``). Nothing looks a tile up by name: names are the admin's to change.

:func:`load_bundled` adds the tiles the library lacks and updates the ones the file ships a newer version
of, **unless the admin edited them** (the row's content no longer hashes to what was loaded): an edited
tile is kept as it is. Labels (what the library and a stage's Tile set tab filter by) are never part of
that content and never reset; a new bundled tile gets the names of the bundled Line rule sets.

Every file entry is a drawing (its ``shapes``); ``paths`` and the measured ``iou`` stay as the record of the
conversion by that script.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core.activity.audit import summarized
from core.names import free_name
from rescue.maps.tile_library import connections, drawing, sets
from rescue.models import RescueTileDesign
from rescue.rules import library as rule_library
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.stage_library import StageLibrary

BUNDLED = Path(__file__).with_name("rcj-line-tiles.json")
#: What "edited" looks at: the fields the editor changes (never the tags, never what is derived).
CONTENT = ("name", "kind", "role", "shapes", "links")
#: Fields a tile once had that the hash still counts, as these values: a tile's hash is stored (its
#: ``bundled_hash``, a stage copy's ``source_hash``), so it must not change.
_HASHED_ONCE = {"image": "", "paths": {}}
NAME_MAX = RescueTileDesign._meta.get_field("name").max_length


def rule_inputs(stage) -> dict | None:
    """The inputs of the stage's rules, or None when it has none or they cannot be read (then no link
    can be checked, and every link stays)."""
    link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
    if link is None:
        return None
    try:
        return link.rule_set.effective_layout()["inputs"]
    except Exception:  # rules of a shape nothing can read (an old format, forged settings)
        return None


def lost(cleared) -> list[dict]:
    """The links the rules have no input for, as ``lost_links`` keeps them."""
    return [{"input": c.input, "count": c.count} for c in cleared]


class TileLibrary(StageLibrary):
    model = RescueTileDesign
    fields = ("kind", "role", "shapes", "edges", "paths", "links", "labels")
    noun = "tile"
    log_key = "tiles"

    def content_hash(self, row):
        return content_hash(vars(row))

    def fill(self, copy, row, **own):
        """A copy of a library tile keeps the links its stage's rules have an input for, remembers
        the others as lost, and once made keeps its labels: they are the stage's."""
        if copy.source:
            inputs = own.pop("inputs") if "inputs" in own else rule_inputs(copy.stage)
            linked = sets.link_attrs(row, inputs)
            own |= {"links": linked.kept, "lost_links": lost(linked.cleared), "origin": row.pk}
            if copy.pk:
                own["labels"] = copy.labels
        return super().fill(copy, row, **own)

    def write(self, stage, plan):
        """In bulk: a stage has more than a hundred tiles."""
        inputs = rule_inputs(stage)
        refreshed = {tile.pk for tile in plan.refresh}
        taken = [
            name for pk, name in self.rows(stage).values_list("pk", "name") if pk not in refreshed
        ]
        made = [RescueTileDesign(stage=stage, source=site) for site in plan.add]
        for tile in [*made, *plan.refresh]:
            name = free_name(taken, tile.source.name, NAME_MAX)
            taken.append(name)
            self.fill(tile, tile.source, inputs=inputs, name=name)
            tile.updated_at = timezone.now()
        with summarized("the stage's rules log one entry for all the tiles"):
            RescueTileDesign.objects.bulk_create(made)
            RescueTileDesign.objects.bulk_update(
                plan.refresh,
                ["name", *self.fields, "lost_links", "edited", "source_hash", "updated_at"],
            )
        return [*made, *plan.refresh]

    def remark(self, rows):
        lossy = sum(1 for tile in rows if tile.lost_links)
        return f"; {lossy} lost links to inputs the rules lack" if lossy else ""


LIBRARY = TileLibrary()


def check(design: RescueTileDesign) -> None:
    """Raise ``ValidationError`` when ``design`` has no valid shapes, its links are not whole numbers,
    or the drawing breaks a rule of :func:`connections.check_design`. Writes the derived ``edges``
    (and no ``paths``)."""
    try:
        design.links = sets.canonical_links(design.links)
        design.paths = {}
        design.shapes = drawing.canonical_shapes(design.shapes)
        if problems := connections.check_design(design):
            raise ValidationError(problems)
        design.edges = connections.design_edges(design)
    except (sets.LinksError, drawing.DrawingError) as error:
        raise ValidationError(str(error)) from error


def library_rule_sets():
    """The library Line rule sets a design can be tagged with."""
    return rule_library.LIBRARY.rows().filter(league_type=RescueRuleSet.League.LINE)


def link_choices(rule_sets=None) -> list[dict]:
    """The inputs a design may link to: the inputs a map enters (ticks, not lists) of ``rule_sets``
    (the library Line rule sets; a stage passes its own rule set), as ``{"id", "name"}`` in first
    seen order. Read from each rule set's effective layout, so a rule set that adds a ticks input
    adds a choice with no code."""
    found: dict[str, dict] = {}
    for rule_set in library_rule_sets() if rule_sets is None else rule_sets:
        labels = {n["id"]: n.get("label") or n["id"] for n in rule_set.definition.get("nodes", [])}
        for input_id, entry in rule_set.effective_layout()["inputs"].items():
            if entry.get("enter") == "map" and "rows" not in entry:
                found.setdefault(input_id, {"id": input_id, "name": labels.get(input_id, input_id)})
    return list(found.values())


def _ensure_rule_sets(names) -> None:
    """Load the bundled library rule sets ``names`` when the library lacks them: their inputs are
    what a tile's links can name."""
    for name in names:
        if not rule_library.LIBRARY.rows().filter(name=name).exists():
            rule_library.LIBRARY.load_bundled(only=name)


def content_hash(content: dict) -> str:
    """The hash of a tile's content (:data:`CONTENT`), the same for a shipped entry and a row that
    holds it: shapes and links are canonicalized first, so saving a tile unchanged in the editor does
    not make it "edited"."""
    canonical = {
        **{f: content[f] for f in CONTENT},
        **_HASHED_ONCE,
        "shapes": drawing.canonical_shapes(content["shapes"]),
        "links": sets.canonical_links(content["links"]),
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


@transaction.atomic
def load_bundled() -> Loaded:
    """Add the bundled designs the library lacks (labelled with the names of the bundled Line rule
    sets) and update the ones the file ships a newer version of; a
    design an admin edited is kept as it is. Matched by the shipped ``id``, never by name."""
    data = json.loads(BUNDLED.read_text(encoding="utf-8"))
    rows = {r.bundled_id: r for r in LIBRARY.rows().exclude(bundled_id="")}
    names = set(LIBRARY.rows().values_list("name", flat=True))
    result = Loaded()
    for entry in data["tiles"]:
        fields = {
            "name": entry["name"],
            "kind": RescueTileDesign.Kind.DRAWING,
            "role": entry.get("role", RescueTileDesign.Role.NORMAL),
            "links": entry["links"],
            "shapes": drawing.canonical_shapes(entry["shapes"]),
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
            names.discard(row.name)
        fields["name"] = free_name(names, fields["name"], NAME_MAX)
        names.add(fields["name"])
        for f, v in fields.items():
            setattr(row, f, v)
        row.edges = connections.design_edges(fields)
        row.bundled_version = entry["version"]
        row.bundled_hash = content_hash(fields)
        if row.pk is None:
            _ensure_rule_sets(data["rule_sets"])
            row.labels = list(data["rule_sets"])
            result.added += 1
        else:
            result.updated += 1
        row.save()
    return result


def relabel(designs, label: str, *, add: bool) -> int:
    """Add ``label`` to each of ``designs`` that lacks it (``add``), or take it off each that has
    it; saves those. Returns how many changed."""
    changed = 0
    for design in designs:
        if (label not in design.labels) is add:
            design.labels = (
                [*design.labels, label] if add else [x for x in design.labels if x != label]
            )
            design.save(update_fields=["labels", "updated_at"])
            changed += 1
    return changed
