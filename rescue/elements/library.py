"""The site library of element types (spec D60): the bundled types by group, the inputs a type may
link to, new ids and copies.

Like the Line tile library and the rule set library: the bundled file (:mod:`rescue.elements.seeds`)
is loaded by group and name and never touches a type an admin made. Stages copy from here
(:mod:`rescue.elements.copies`); a map embeds what it uses (:mod:`rescue.elements.embed`).
"""

from __future__ import annotations

import re

from django.db import transaction

from core.web.library_copy import library_copy_name
from rescue.elements import embed, seeds
from rescue.elements.schema import BUILTIN_TYPES, validate_type
from rescue.models import RescueElementType
from rescue.rules import library as rule_library
from rescue.rules.models import RescueRuleSet

LEAGUES = tuple(RescueElementType.League.values)
NAME_MAX = RescueElementType._meta.get_field("name").max_length


def site_rows(league: str = ""):
    rows = RescueElementType.objects.filter(stage__isnull=True)
    return rows.filter(league=league) if league else rows


def free_id(base: str, league: str, stage) -> str:
    """A type id made from ``base`` (a name or an id) that no row of ``stage`` (``None``: the site
    library) holds for ``league`` and that is no built-in type: ``cone``, ``cone-2``, ..."""
    slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:50] or "type"
    taken = {
        row["document"].get("id")
        for row in RescueElementType.objects.filter(stage=stage, league=league).values("document")
    } | set(BUILTIN_TYPES)
    candidate, n = slug, 1
    while candidate in taken:
        n += 1
        candidate = f"{slug}-{n}"
    return candidate


def free_name(taken, name: str) -> str:
    """``name``, else ``name (2)``, ``name (3)``, ...: the first not in ``taken`` (any case)."""
    taken = {t.lower() for t in taken}
    candidate, n = name, 1
    while candidate.lower() in taken:
        n += 1
        suffix = f" ({n})"
        candidate = name[: NAME_MAX - len(suffix)] + suffix
    return candidate


@transaction.atomic
def load_bundled() -> int:
    """Add the bundled types missing from the library and restore the ones that differ from the
    committee's (matched by league, group and name). Types an admin added, copied or changed
    (``edited``) are not touched. Returns how many rows were written."""
    written = 0
    for league in LEAGUES:
        for doc in seeds.seed_types(league).values():
            row = RescueElementType.objects.filter(
                stage=None, league=league, group=doc["group"], name=doc["name"]
            ).first()
            if row is None:
                row = RescueElementType()
            elif row.edited or row.document == doc:
                continue
            row.set_document(doc)
            row.save()
            written += 1
    return written


def ensure_loaded(league: str) -> None:
    """Load the bundled types when the library has none of ``league`` yet (a new site)."""
    if not site_rows(league).exists():
        load_bundled()


def link_choices(league: str, tournament=None) -> list[dict]:
    """The inputs a type of ``league`` may link to, in first seen order: ``{"id", "name", "list",
    "fields"}`` with the choice fields (key, label, options) the map fills in (a victim's type and
    state), read from each library rule set of the league (and the tournament's own, when given)
    through its effective layout. ``list``: a List input, one row per element, so its types have
    options. An input of a rule set that adds one is a choice with no code."""
    rule_sets = list(rule_library.library_rows().filter(league_type=league))
    if tournament is not None:
        rule_sets += RescueRuleSet.objects.filter(
            tournament=tournament, league_type=league, archived=False
        )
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
                {
                    "id": node["id"],
                    "name": node.get("label") or node["id"],
                    "list": False,
                    "fields": [],
                },
            )
            if elements:
                choice["list"] = True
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
    rows = RescueElementType.objects.filter(stage=stage, league=stage.stage_type)
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row.group, []).append(embed.embedded(row))
    return {
        "embedded_defaults": list(BUILTIN_TYPES.values()),
        "library": [{"group": g, "types": types} for g, types in groups.items()],
    }


def copy_in_library(row: RescueElementType) -> RescueElementType:
    """A new site row "Copy of <name>" with ``row``'s type under a new id, in the same group."""
    taken = site_rows(row.league).filter(group=row.group).values_list("name", flat=True)
    name = library_copy_name(taken, row.name, NAME_MAX)
    doc = validate_type(
        {**row.document, "name": name, "id": free_id(row.document["id"], row.league, None)}
    )
    copy = RescueElementType()
    copy.set_document(doc)
    copy.save()
    return copy
