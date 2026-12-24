"""Element types get options (shape 57), in the stored types and the maps' copies and placements.

* A Maze type no longer ends a stretch (the library's Checkpoint had the flag).
* A Maze type of victims (it fixes a victim type or state, or has rings that decide the state) gets
  options: the states move from its link into them, and each placement names one. A placement's
  state and rings pick its option, so it keeps what it gave the rules; a fake cognitive target is
  now "No victim".

Hand fields of a type and every other attribute of a placement stay as they are. There is no reverse:
the step changes no schema, the code before it reads the new documents (it ignores ``options``), and
rebuilding the old form of an edited option list is not possible."""

import hashlib
import importlib
import json

from django.db import migrations

from core.activity.migration_audit import summary

MIGRATION = "rescue.0011_element_type_options"
_HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-15 -15 30 30" width="100%" height="100%">'


def _face(colour: str, mouth: str) -> dict:
    """``rescue.elements.icons.ICONS["face_..."]`` as of writing (a test holds them equal)."""
    return {
        "kind": "svg",
        "value": f'{_HEAD}<circle fill="{colour}" r="14" stroke="#1f2937" stroke-width="1.4"/>'
        '<circle cx="-4.5" cy="-4" fill="#1f2937" r="1.7"/>'
        '<circle cx="4.5" cy="-4" fill="#1f2937" r="1.7"/>'
        f'<path d="{mouth}" fill="none" stroke="#1f2937" stroke-linecap="round" stroke-width="1.6"/></svg>',
    }


FACES = {
    "harmed": _face("#fca5a5", "M-6 7Q0 0 6 7"),
    "stable": _face("#fde68a", "M-6 5H6"),
    "unharmed": _face("#bbf7d0", "M-6 3Q0 10 6 3"),
}


#: What the bundled types got after 0005's copy of them (0009).
SINCE_0005 = {
    ("maze", "checkpoint"): {"placement": "fill"},
    ("line", "zone_exit"): {"link": {"input": "ticks1", "values": {}}},
}


def content_hash(doc: dict) -> str:
    """``rescue.elements.schema.content_hash`` as of writing, frozen (as in 0005)."""
    body = {k: v for k, v in doc.items() if k not in ("source", "hash")}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]


def _option(id_: str, icon, *, state: str = "", none: bool = False) -> dict:
    values = {"state": state} if state and state != "unharmed" else {}
    return {"id": id_, "name": id_.capitalize(), "values": values, "none": none, "icon": icon}


def _options_of(doc: dict, rings: dict | None) -> list[dict]:
    link = doc["link"]
    fixed = link["values"].get("state")
    if rings and rings.get("decides") == "state" and not fixed:
        rule = rings["rings"]
        states = sorted(rule["states"].items(), key=lambda item: -item[1])
        options = [_option(n, {"kind": "rings", "sum": v}, state=n) for n, v in states]
        if other := rule.get("other"):
            options.append(_option(other, {"kind": "rings", "sum": "other"}, none=True))
        return options
    if fixed:
        return [_option(str(fixed), doc["icon"], state=str(fixed))]
    text = (doc["icon"] or {}).get("kind") == "text"
    return [_option(n, None if text else face, state=n) for n, face in FACES.items()]


def convert_type(doc: dict) -> dict:
    """The stored type document in the option form (itself when nothing changes)."""
    if doc.get("league") != "maze" or doc.get("options"):
        return doc
    out = {**doc, "effects": {**doc.get("effects", {}), "ends_stretch": False}}
    link = doc.get("link")
    rings = next((f for f in doc.get("fields", []) if f["kind"] == "rings"), None)
    victims = link and (
        link["input"] == "in_victims"
        or {"type", "state"} & set(link["values"])
        or (rings or {}).get("decides")
    )
    if not victims:
        return out
    out["options"] = _options_of(doc, rings)
    out["link"] = {**link, "values": {k: v for k, v in link["values"].items() if k != "state"}}
    out["fields"] = [{k: v for k, v in f.items() if k != "decides"} for f in doc.get("fields", [])]
    return out


def _picked(old: dict, options: list[dict], attrs: dict) -> str:
    """The id of the option that gives what the placement gave before."""
    ids = [o["id"] for o in options]
    rings = next((f for f in old.get("fields", []) if f["kind"] == "rings"), None)
    wanted = attrs.get("state")
    if rings and any((o["icon"] or {}).get("kind") == "rings" for o in options):
        rule, pattern = rings["rings"], attrs.get(rings["key"])
        if isinstance(pattern, list) and all(c in rule["colours"] for c in pattern):
            total = sum(rule["colours"][c] for c in pattern)
            wanted = next((n for n, v in rule["states"].items() if v == total), rule.get("other"))
    if wanted in ids:
        return wanted
    # no state said: it gave none
    return "unharmed" if "unharmed" in ids else ids[0]


def convert_map(definition, hashes: dict[str, str]):
    """``definition`` with its types converted and each placement of one naming its option, or None
    when nothing changes. ``hashes``: the old hash of a source type to its new one."""
    if not isinstance(definition, dict) or not isinstance(definition.get("types"), list):
        return None
    types, converted = [], {}
    for old in definition["types"]:
        try:
            new = convert_type(old)
        except KeyError, TypeError, AttributeError:  # not a readable type: the map never opened
            new = old
        if new != old:
            new = {**new, "hash": hashes.get(old.get("hash"), old.get("hash", ""))}
            converted[old.get("id")] = (old, new)
        types.append(new)
    if not converted:
        return None
    elements = []
    for element in definition.get("elements") or []:
        old, new = converted.get(element.get("type"), (None, {}))
        if options := new.get("options"):
            attrs = dict(element.get("attrs") or {})
            option = _picked(old, options, attrs)
            attrs.pop("state", None)
            element = {**element, "attrs": attrs, "option": option}
            element.pop("reset", None)
        elements.append(element)
    return {**definition, "types": types, "elements": elements}


def to_options(apps, schema_editor):
    Type = apps.get_model("rescue", "RescueElementType")
    RescueMap = apps.get_model("rescue", "RescueMap")
    #: the bundled types as they were: a library row that differs was changed by an admin
    seeds = importlib.import_module("rescue.migrations.0005_stage_element_types").SEEDS
    bundled: dict[tuple, list] = {}
    for doc in (d for rows in seeds.values() for d in rows):
        key = (doc["league"], doc["group"], doc["name"])
        bundled[key] = [doc, {**doc, **SINCE_0005.get((doc["league"], doc["id"]), {})}]
    hashes: dict[str, str] = {}
    rows = list(Type.objects.select_related("stage__league").order_by("id"))
    changed: dict[int, int] = {}
    for row in rows:
        old = row.document
        if row.stage_id is None:
            shipped = bundled.get((row.league, row.group, row.name))
            row.edited = row.edited or (shipped is not None and old not in shipped)
        new = convert_type(old)
        if new != old:
            hashes[content_hash(old)] = content_hash(new)
            row.document = new
            if row.stage_id is not None:
                changed[row.stage.league.tournament_id] = (
                    changed.get(row.stage.league.tournament_id, 0) + 1
                )
    for row in rows:
        row.source_hash = hashes.get(row.source_hash, row.source_hash)
    Type.objects.bulk_update(rows, ["document", "source_hash", "edited"])
    maps: dict[int, int] = {}
    for map_row in RescueMap.objects.select_related("stage__league").iterator():
        definition = convert_map(map_row.definition, hashes)
        if definition is None:
            continue
        map_row.definition = definition
        map_row.save(update_fields=["definition"])
        tournament_id = map_row.stage.league.tournament_id
        maps[tournament_id] = maps.get(tournament_id, 0) + 1
    for tournament_id in sorted({*changed, *maps}):
        text = f"{changed.get(tournament_id, 0)} types, {maps.get(tournament_id, 0)} maps"
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"element types with options": [None, text]},
            note=(
                "Maze element types now list the options picked on the map. A Maze checkpoint no "
                "longer ends a stretch, and a fake cognitive target scores nothing."
            ),
            migration=MIGRATION,
        )


class Migration(migrations.Migration):
    dependencies = [("rescue", "0009_judge_screens")]

    operations = [migrations.RunPython(to_options, migrations.RunPython.noop)]
