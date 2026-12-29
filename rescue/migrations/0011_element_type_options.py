"""Element types get options (shape 57), in the stored types and the maps' copies and placements.

* A Maze type no longer ends a stretch (the library's Checkpoint had the flag).
* A Maze type of victims (it fixes a victim type or state, or has rings that decide the state) gets
  options: the states move from its link into them, and each placement names one. A placement's
  state and rings pick its option, so it keeps what it gave the rules; a fake cognitive target is
  now "No victim".

Hand fields of a type and every other attribute of a placement stay as they are.

The reverse writes the old form back: states into the link (a type of one option) or into
``attrs.state``, ``decides`` on the rings, "Ends a stretch" on the types linked to the checkpoint
input, and the hashes to match. It cannot bring back what the old form had no place for, and picks
what lets the map open:

* Options an organizer added or edited go with their names and icons; a placement keeps the values
  its option gave, in its attributes.
* "No victim" on a type without rings gives no state (the old code still counts the victim). With
  rings it gets the rings of a fake and is marked "fake".
* The old code reads a cognitive target's state from its rings, so rings that no longer give what
  the option gave are drawn again (another printed target). An option without a state, or with one
  the ring rule lacks, becomes an unharmed target.
* "Unharmed" and "no state said" both come back as ``unharmed``, which scores the same unless the
  rules list it.
* "Ends a stretch" follows the checkpoint input: a type of the organizer's own that had it without
  that link stays without it, and one with the link that never had it gets it.
* A type edited down to one option fixes that state; an unmarked fake target comes back marked.
* The ``edited`` marks stay, and a ``reset`` note on an option is dropped."""

import hashlib
import importlib
import itertools
import json
import re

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


def _id(state: str) -> str:
    """A state key (a rule set's: it may hold a space) as an option id."""
    return re.sub(r"[^A-Za-z0-9._:-]+", "-", state).strip("-._:")[:60] or "option"


def _option(name: str, icon, listed: set, *, state: str = "", none: bool = False) -> dict:
    # "unharmed" is a value only for rules that list it
    values = {"state": state} if state and (state != "unharmed" or state in listed) else {}
    return {"id": _id(name), "name": name.capitalize(), "values": values, "none": none, "icon": icon}


def _options_of(doc: dict, rings: dict | None, listed: set) -> list[dict]:
    link = doc["link"]
    fixed = link["values"].get("state")
    if rings and rings.get("decides") == "state" and not fixed:
        rule = rings["rings"]
        states = sorted(rule["states"].items(), key=lambda item: -item[1])
        options = [_option(n, {"kind": "rings", "sum": v}, listed, state=n) for n, v in states]
        if other := rule.get("other"):
            options.append(_option(other, {"kind": "rings", "sum": "other"}, listed, none=True))
        return options
    if fixed:
        return [_option(str(fixed), doc["icon"], listed, state=str(fixed))]
    text = (doc["icon"] or {}).get("kind") == "text"
    faces = {**FACES, **{n: None for n in sorted(listed - set(FACES))}}  # states of own rules
    options = [_option(n, None if text else face, listed, state=n) for n, face in faces.items()]
    if "unharmed" in listed:  # what a placement that never said a state gave: none
        options.append(_option("not said", None, listed))
    return options


def _told_apart(options: list[dict]) -> list[dict]:
    """``options`` with ids and names that differ (two state keys may read the same)."""
    ids, names = set(), set()
    for option in options:
        id_, name, n = option["id"], option["name"], 1
        while option["id"] in ids or option["name"].casefold() in names:
            n += 1
            option["id"], option["name"] = f"{id_[:56]}-{n}", f"{name} ({n})"
        ids.add(option["id"])
        names.add(option["name"].casefold())
    return options


def convert_type(doc: dict, listed: set = frozenset()) -> dict:
    """The stored type document in the option form (itself when nothing changes). ``listed``: the
    victim states of the tournament's own rule sets."""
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
    out["options"] = _told_apart(_options_of(doc, rings, listed))
    out["link"] = {**link, "values": {k: v for k, v in link["values"].items() if k != "state"}}
    out["fields"] = [{k: v for k, v in f.items() if k != "decides"} for f in doc.get("fields", [])]
    return out


def _new_hash(old: dict, new: dict, hashes: dict[str, str]) -> str:
    """The hash of a map's converted copy ``new``: its source's new one; a copy the map had not
    changed stays unchanged, also when its source has moved on since."""
    had = old.get("hash", "")
    if had in hashes:
        return hashes[had]
    return content_hash(new) if had == content_hash(old) else had


def _picked(old: dict, options: list[dict], attrs: dict) -> str:
    """The id of the option that gives what the placement gave before."""
    ids = [o["id"] for o in options]
    rings = next((f for f in old.get("fields", []) if f["kind"] == "rings"), None)
    wanted = attrs.get("state")
    if rings and any((o["icon"] or {}).get("kind") == "rings" for o in options):
        rule, pattern = rings["rings"], attrs.get(rings["key"])
        wanted = rule.get("other")  # no full pattern counted as a fake
        if (
            isinstance(pattern, list)
            and len(pattern) == rule.get("count", 5)
            and all(c in rule["colours"] for c in pattern)
        ):
            total = sum(rule["colours"][c] for c in pattern)
            wanted = next((n for n, v in rule["states"].items() if v == total), rule.get("other"))
    if wanted is not None:
        same = next((o["id"] for o in options if o["values"].get("state") == wanted), None)
        if same or wanted in ids:
            return same or wanted
    # no state said: it gave none ("fake" rings of another name land on "No victim")
    if rings and wanted == rings["rings"].get("other"):
        return next((o["id"] for o in options if o["none"]), ids[0])
    return next((o["id"] for o in options if not o["values"] and not o["none"]), ids[0])


def _own_values(old: dict, attrs: dict) -> dict:
    """What a placement said that only an option can give now: its attributes that are no field of
    its type (a type of "Any" victim type left the victim type to the placement)."""
    fixed = (old.get("link") or {}).get("values") or {}
    skip = {f["key"] for f in old.get("fields", [])} | set(fixed) | {"state", "name"}
    return {k: v for k, v in attrs.items() if k not in skip and isinstance(v, str)}


def _giving(options: list[dict], picked: str, own: dict) -> str:
    """The id of an option that gives what ``picked`` gives and ``own``, added when none does."""
    option = next(o for o in options if o["id"] == picked)
    if not own or option["none"]:
        return picked
    values = dict(sorted({**option["values"], **own}.items()))
    if (option["icon"] or {}).get("kind") == "rings":
        option["values"] = values  # one option per ring total: it cannot be doubled
        return picked
    label = ", ".join(own[k] for k in sorted(own))
    wanted = {**option, "name": f"{option['name']} ({label})", "values": values}
    for other in options:
        if (other["name"], other["values"]) == (wanted["name"], values):
            return other["id"]
    options.append({**wanted, "id": _id(f"{picked}-{label}")})
    return _told_apart(options)[-1]["id"]


def listed_states(definition) -> set:
    """The keys of the "state" choice field of a rule graph's victims list."""
    try:
        return {
            option["key"]
            for node in definition["nodes"]
            if node.get("id") == "in_victims"
            for field in node["settings"]["fields"]
            if field["key"] == "state"
            for option in field["options"]
        }
    except KeyError, TypeError, AttributeError:
        return set()


def convert_map(definition, hashes: dict[str, str], listed: set = frozenset()):
    """``definition`` with its types converted and each placement of one naming its option, or None
    when nothing changes. ``hashes``: the old hash of a source type to its new one."""
    if not isinstance(definition, dict) or not isinstance(definition.get("types"), list):
        return None
    types, converted = [], {}
    for old in definition["types"]:
        try:
            new = convert_type(old, listed)
        except KeyError, TypeError, AttributeError:  # not a readable type: the map never opened
            new = old
        if new != old:
            new = {**new, "hash": _new_hash(old, new, hashes)}
            converted[old.get("id")] = (old, new)
        types.append(new)
    if not converted:
        return None
    elements = []
    for element in definition.get("elements") or []:
        old, new = converted.get(element.get("type"), (None, {}))
        if options := new.get("options"):
            attrs = dict(element.get("attrs") or {})
            option = _giving(options, _picked(old, options, attrs), _own_values(old, attrs))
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
    #: tournament id -> the victim states of its own rule sets
    states: dict[int, set] = {}
    RuleSet = apps.get_model("rescue", "RescueRuleSet")
    for tournament_id, graph in RuleSet.objects.filter(tournament__isnull=False).values_list(
        "tournament_id", "definition"
    ):
        states.setdefault(tournament_id, set()).update(listed_states(graph))
    #: (tournament id, None for the library) -> old hash of a type to its new one
    hashes: dict[int | None, dict[str, str]] = {None: {}}
    rows = list(Type.objects.select_related("stage__league").order_by("stage_id", "id"))
    rows.sort(key=lambda r: r.stage_id is not None)  # the library first
    changed: dict[int, int] = {}
    for row in rows:
        old = row.document
        tournament_id = None if row.stage_id is None else row.stage.league.tournament_id
        if row.stage_id is None:
            shipped = bundled.get((row.league, row.group, row.name))
            row.edited = row.edited or (shipped is not None and old not in shipped)
        else:  # "changed here" compares with the library's hash
            row.source_hash = hashes[None].get(row.source_hash, row.source_hash)
        new = convert_type(old, states.get(tournament_id, set()))
        if row.source_id and new != convert_type(old):
            row.edited = True  # "Update from the library" must not take the own states away
        if new != old:
            hashes.setdefault(tournament_id, {})[content_hash(old)] = content_hash(new)
            row.document = new
            if tournament_id is not None:
                changed[tournament_id] = changed.get(tournament_id, 0) + 1
    Type.objects.bulk_update(rows, ["document", "source_hash", "edited"])
    maps: dict[int, int] = {}
    for map_row in RescueMap.objects.select_related("stage__league").iterator():
        tournament_id = map_row.stage.league.tournament_id
        definition = convert_map(
            map_row.definition,
            {**hashes[None], **hashes.get(tournament_id, {})},
            states.get(tournament_id, set()),
        )
        if definition is None:
            continue
        map_row.definition = definition
        # a new updated_at: a builder page opened before cannot save the old form over this
        map_row.save(update_fields=["definition", "updated_at"])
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


# --- the reverse -----------------------------------------------------------------------------


def _ringed(options: list[dict]) -> bool:
    return any((o["icon"] or {}).get("kind") == "rings" for o in options)


def restore_type(doc: dict) -> dict:
    """The type document in the old form (itself when nothing changes)."""
    if doc.get("league") != "maze":
        return doc
    out = dict(doc)
    link = doc.get("link")
    if link and link["input"] == "in_checkpoint":  # the Maze Checkpoint had the flag
        out["effects"] = {**doc.get("effects", {}), "ends_stretch": True}
    options = out.pop("options", None)
    if not options:
        return out
    if _ringed(options):
        out["fields"] = [
            {**f, "decides": "state"} if f["kind"] == "rings" else f for f in doc.get("fields", [])
        ]
    elif link:
        states = {
            o["values"].get("state") or (o["id"].split("-")[0] == "unharmed" and "unharmed")
            for o in options
        }
        if len(states) == 1 and (state := states.pop()):  # the state the type fixed
            out["link"] = {**link, "values": {**link["values"], "state": state}}
    return out


def _ring_state(pattern, rule: dict) -> str | None:
    """``rescue.maps.rings.rings_state`` as of writing."""
    if (
        not isinstance(pattern, list)
        or len(pattern) != rule.get("count", 5)
        or any(c not in rule["colours"] for c in pattern)
    ):
        return None
    total = sum(rule["colours"][c] for c in pattern)
    return next((n for n, v in rule["states"].items() if v == total), rule.get("other", ""))


def _ring_pattern(state: str, rule: dict) -> list[str] | None:
    every = itertools.product(sorted(rule["colours"]), repeat=rule.get("count", 5))
    return next((list(p) for p in every if _ring_state(list(p), rule) == state), None)


def _restored_attrs(new: dict, old: dict, element: dict) -> dict:
    """What the old code reads of a placement: the values its option gave and its type does not."""
    options = new["options"]
    option = next((o for o in options if o["id"] == element.get("option")), options[0])
    attrs = dict(element.get("attrs") or {})
    attrs.pop("state", None)  # the new code ignored it
    fixed = (old.get("link") or {}).get("values") or {}
    attrs.update({k: v for k, v in option["values"].items() if k not in fixed})
    rings = next((f for f in new.get("fields", []) if f["kind"] == "rings"), None)
    if rings and _ringed(options):  # the old code reads the state off the rings; a fake is marked
        attrs.pop("state", None)
        rule = rings["rings"]
        wanted = rule.get("other") if option["none"] else option["values"].get("state", "unharmed")
        if wanted != rule.get("other") and wanted not in rule["states"]:
            wanted = "unharmed"
        if _ring_state(attrs.get(rings["key"]), rule) != wanted:
            attrs[rings["key"]] = _ring_pattern(wanted, rule) or attrs.get(rings["key"])
        if option["none"] and rule.get("other"):
            attrs["state"] = rule["other"]
    elif option["id"] == "unharmed" and "state" not in fixed:
        attrs.setdefault("state", "unharmed")
    return attrs


def restore_map(definition, hashes: dict[str, str]):
    """:func:`convert_map` undone, or None when nothing changes."""
    if not isinstance(definition, dict) or not isinstance(definition.get("types"), list):
        return None
    types, restored = [], {}
    for new in definition["types"]:
        try:
            old = restore_type(new)
        except KeyError, TypeError, AttributeError:
            old = new
        if old != new:
            old = {**old, "hash": _new_hash(new, old, hashes)}
            restored[new.get("id")] = (new, old)
        types.append(old)
    if not restored:
        return None
    elements = []
    for element in definition.get("elements") or []:
        new, old = restored.get(element.get("type"), ({}, {}))
        if new.get("options"):
            element = {**element, "attrs": _restored_attrs(new, old, element)}
            element.pop("option", None)
            reset = {k: v for k, v in element.pop("reset", {}).items() if k != "option"}
            if reset:
                element["reset"] = reset
        elements.append(element)
    return {**definition, "types": types, "elements": elements}


def to_fields(apps, schema_editor):
    Type = apps.get_model("rescue", "RescueElementType")
    RescueMap = apps.get_model("rescue", "RescueMap")
    hashes: dict[int | None, dict[str, str]] = {None: {}}
    rows = list(Type.objects.select_related("stage__league").order_by("stage_id", "id"))
    rows.sort(key=lambda r: r.stage_id is not None)  # the library first
    changed: dict[int, int] = {}
    for row in rows:
        new = row.document
        tournament_id = None if row.stage_id is None else row.stage.league.tournament_id
        if row.stage_id is not None:
            row.source_hash = hashes[None].get(row.source_hash, row.source_hash)
        old = restore_type(new)
        if old != new:
            hashes.setdefault(tournament_id, {})[content_hash(new)] = content_hash(old)
            row.document = old
            if tournament_id is not None:
                changed[tournament_id] = changed.get(tournament_id, 0) + 1
    Type.objects.bulk_update(rows, ["document", "source_hash"])
    maps: dict[int, int] = {}
    for map_row in RescueMap.objects.select_related("stage__league").iterator():
        tournament_id = map_row.stage.league.tournament_id
        definition = restore_map(
            map_row.definition, {**hashes[None], **hashes.get(tournament_id, {})}
        )
        if definition is None:
            continue
        map_row.definition = definition
        # a new updated_at: a builder page opened before cannot save the old form over this
        map_row.save(update_fields=["definition", "updated_at"])
        maps[tournament_id] = maps.get(tournament_id, 0) + 1
    for tournament_id in sorted({*changed, *maps}):
        text = f"{changed.get(tournament_id, 0)} types, {maps.get(tournament_id, 0)} maps"
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"element types with options": [text, None]},
            note=(
                "Maze element types no longer list options: each victim's state is back in its "
                "type or on the map. Options added or edited since are gone."
            ),
            migration=MIGRATION,
        )


class Migration(migrations.Migration):
    dependencies = [("rescue", "0009_judge_screens")]

    operations = [migrations.RunPython(to_options, to_fields)]
