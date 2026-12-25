"""The library of element types: the site's, by league and group, and each Line or Maze stage's own
copies. The bundled types are :mod:`rescue.elements.seeds`. Editing a type never changes a map: a
map embeds what it uses (:mod:`rescue.elements.embed`)."""

from __future__ import annotations

import re

from rescue.elements import embed, seeds
from rescue.elements.schema import BUILTIN_TYPES, content_hash, validate_type
from rescue.models import RescueElementType
from rescue.rules import library as rule_library
from rescue.stage_library import StageLibrary

LEAGUES = tuple(RescueElementType.League.values)


def _ids(stage, league: str) -> set[str]:
    rows = RescueElementType.objects.filter(stage=stage, league=league)
    return {document.get("id") for document in rows.values_list("document", flat=True)}


def free_id(base: str, league: str, stage) -> str:
    """A type id made from ``base`` (a name or an id) that no row of ``stage`` (``None``: the site
    library) holds for ``league`` and that is no built-in type: ``cone``, ``cone-2``, ..."""
    slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:50] or "type"
    taken = _ids(stage, league) | set(BUILTIN_TYPES)
    candidate, n = slug, 1
    while candidate in taken:
        n += 1
        candidate = f"{slug}-{n}"
    return candidate


class ElementLibrary(StageLibrary):
    model = RescueElementType
    fields = ("league", "group", "document")
    bundled_key = ("league", "group", "name")
    noun = "type"
    log_key = "element types"

    def rows(self, owner=None):
        rows = super().rows(owner)
        # A stage whose type changed keeps the types of its old league, out of sight.
        return rows if owner is None else rows.filter(league=owner.stage_type)

    def beside(self, row, owner):
        return self.rows(owner).filter(league=row.league, group=row.group)

    def content_hash(self, row):
        return content_hash(row.document)

    def fill(self, copy, row, *, name, **own):
        """The type itself holds its name and id. A copy keeps the id it has, which maps embed; a
        new one takes the row's, or a free one when a type of the stage has it."""
        id_ = copy.document.get("id") or row.document["id"]
        if copy.pk is None and id_ in _ids(copy.stage, row.league):
            id_ = free_id(id_, row.league, copy.stage)
        document = validate_type({**row.document, "name": name, "id": id_})
        return super().fill(copy, row, name=name, document=document, **own)

    def bundled(self):
        return [
            {"league": league, "group": doc["group"], "name": doc["name"], "document": doc}
            for league in LEAGUES
            for doc in seeds.seed_types(league).values()
        ]


LIBRARY = ElementLibrary()


def ensure_loaded(league: str) -> None:
    """Load the bundled types when the library has none of ``league`` yet (a new site)."""
    if not LIBRARY.rows().filter(league=league).exists():
        LIBRARY.load_bundled()


def provision(stage) -> int:
    """Give a stage that has no element types of its league yet a copy of the library's, loaded
    first on a new site; a stage that has some keeps what it has. Returns how many were copied."""
    if stage.stage_type not in LEAGUES or LIBRARY.rows(stage).exists():
        return 0
    ensure_loaded(stage.stage_type)
    return LIBRARY.provision(stage, LIBRARY.rows().filter(league=stage.stage_type))


def link_choices(league: str, tournament=None) -> list[dict]:
    """The inputs a type of ``league`` may link to, in first seen order: ``{"id", "name", "fields"}``
    with the choice fields (key, label, options) the map fills in (a victim's type and state), read
    from each library rule set of the league (and the tournament's own, when given) through its
    effective layout. An input of a rule set that adds one is a choice with no code."""
    rule_sets = list(rule_library.LIBRARY.rows().filter(league_type=league))
    if tournament is not None:
        rule_sets += rule_library.LIBRARY.rows(tournament).filter(league_type=league)
    found: dict[str, dict] = {}
    for rule_set in rule_sets:
        inputs = rule_set.effective_layout().get("inputs", {})
        for node in rule_set.definition.get("nodes", []):
            entry = inputs.get(node.get("id"))
            if not entry:
                continue
            ticks = node.get("type") == "ticks" and entry.get("enter") == "map"
            elements = node.get("type") == "list" and entry.get("rows") == "element"
            if not (ticks or elements):
                continue
            choice = found.setdefault(
                node["id"],
                {"id": node["id"], "name": node.get("label") or node["id"], "fields": []},
            )
            if elements:
                _merge_fields(choice, node, entry)
    return list(found.values())


def _merge_fields(choice: dict, node: dict, entry: dict) -> None:
    by_key = {f["key"]: f for f in choice["fields"]}
    for field in (node.get("settings") or {}).get("fields") or []:
        if field.get("kind") != "choice" or (entry.get("fields") or {}).get(field["key"]) != "map":
            continue
        have = by_key.setdefault(
            field["key"], {"key": field["key"], "label": field.get("label") or field["key"]}
        )
        options = dict(have.get("options", []))
        options.update({o["key"]: o.get("label") or o["key"] for o in field.get("options", [])})
        have["options"] = list(options.items())
    choice["fields"] = list(by_key.values())


def types_for_stage(stage) -> dict:
    """What the map editor's "Add type" picker offers on a map of ``stage``: the types every map
    holds (``embedded_defaults``, the built-in ones) and the stage's own types, by group
    (``library``), each type as a map embeds it (with its ``source`` and ``hash``)."""
    groups: dict[str, list[dict]] = {}
    for row in LIBRARY.rows(stage):
        groups.setdefault(row.group, []).append(embed.embedded(row))
    return {
        "embedded_defaults": list(BUILTIN_TYPES.values()),
        "library": [{"group": g, "types": types} for g, types in groups.items()],
    }
