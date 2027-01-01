"""The element type (spec D61 to D64): what a map file embeds, what the element library stores.

One pure module, used by the map format, the library pages and the public builder::

    {"id": "cognitive", "name": "Cognitive target", "group": "Maze victims 2027", "league": "maze",
     "icon": {"kind": "svg" | "png" | "text", "value": "..."} | None,
     "placement": "icon" | "fill" | "wall" | "corner",   (``wall``: on a tile edge, D101)
     "colour": "#111827",
     "role": "" | "start",
     "link": {"input": "in_victims", "values": {"type": "other"}} | None,
     "effects": {"no_entry": false, "ends_stretch": false, "zone_entrance": false, "zone_exit": false},
     "fields": [{"key", "label", "kind": "text" | "number" | "tick" | "choice" | "rings",
                 "show_on_map": false, ...}],
     "options": [{"id", "name", "values": {"state": "harmed"}, "none": false,
                  "icon": None | {"kind": "svg" | "png" | "text", "value"} |
                          {"kind": "rings", "sum": 2 | "other"}}],   (left out when empty)
     "source": "library:cognitive" | "stage:12" | "builtin" | "", "hash": ""}

``link`` names the rule set input a placement feeds (``values``: the field values the type fixes);
None: a map-only type. ``options`` (:mod:`rescue.elements.options`; a Maze type) are what an
organizer picks from on the map. ``effects`` are what the algorithms read (:data:`EFFECTS`); a name this site
does not know is kept as it is. Each effect and role says where it applies (:data:`EFFECT_SCOPE`,
:data:`ROLE_SCOPE`: leagues and placements); :func:`validate_type` refuses one on a type outside that
(the evacuation zone's entrance and exit are Line types placed on a tile edge, D101; "Blocks the tile" is
Maze; the cognitive target's rings are Maze: :data:`FIELD_SCOPE`). ``role`` (:data:`ROLES`, D86) is what the algorithms read to know a
type is *the* start of a Maze map: set by the type, never found by name; a role this site does not
know is kept as it is. ``fields`` are the hand fields of a placement (the linked input's own
map-side fields appear in the builder without being listed here); a field of a kind this site does
not know is kept and shown read only. :func:`validate_type` canonicalizes (the same type always gives
the same dict, so it hashes and round-trips) and refuses what breaks the shape with a plain sentence.
"""

from __future__ import annotations

import hashlib
import json
import math
import re

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from rescue.elements.icons_upload import MAX_BYTES, IconError, validate_icon

#: ``wall`` is "on a tile edge": the edge a Maze victim sits on is a wall, the edge a Line zone door
#: sits on is the door (D101); one stored placement, one concept, for both leagues.
PLACEMENTS = ("icon", "fill", "wall", "corner")
LEAGUES = ("line", "maze", "")
#: Effects the algorithms read: name -> what it does, in the words of the type form's checkbox.
EFFECTS = {
    "no_entry": gettext_noop("Blocks the tile"),
    "ends_stretch": gettext_noop("Ends a stretch"),
    "zone_entrance": gettext_noop("Evacuation zone entrance"),
    "zone_exit": gettext_noop("Evacuation zone exit"),
}
#: What each effect means, as the type form's line under its checkbox.
EFFECT_HINTS = {
    "no_entry": gettext_noop("The robot treats it as walled all round."),
    "ends_stretch": gettext_noop("The route is cut into stretches here."),
    "zone_entrance": gettext_noop(
        "The line ends here, on the tile before the zone; the edge faces the gap."
    ),
    "zone_exit": gettext_noop(
        "The line begins again here, on the tile before the exit gap; the edge faces the gap."
    ),
}
WHOLE_TILE = ("icon", "fill")
#: Where an effect applies: the leagues and placements it is valid for (a name left out is valid
#: anywhere). The type form offers an effect only for the type's league and enables it only on its
#: placements; :func:`validate_type` refuses it elsewhere. What the algorithms read: ``no_entry`` is
#: the Maze tile a robot may not enter (the placement rules treat a type on a whole tile only),
#: ``ends_stretch`` the Line route's checkpoint.
EFFECT_SCOPE = {
    "no_entry": {"leagues": ("maze",), "placements": WHOLE_TILE},
    "ends_stretch": {"leagues": ("line",), "placements": PLACEMENTS},
    "zone_entrance": {"leagues": ("line",), "placements": ("wall",)},
    "zone_exit": {"leagues": ("line",), "placements": ("wall",)},
}
#: Roles an element type may carry (spec D86), declared once like the effects: name -> what it means,
#: in the words of the type form's select. A role is for a placement on a whole tile (``icon`` or
#: ``fill``); at most one element of a role start may be on a map (the checks say so).
ROLES = {"start": gettext_noop("Start: the route begins on this tile (one per map)")}
#: A role in one word, as the type list shows it.
ROLE_TITLES = {"start": gettext_noop("Start")}
ROLE_PLACEMENTS = WHOLE_TILE
#: Where a role applies, as :data:`EFFECT_SCOPE` (a type of no league may carry it too).
ROLE_SCOPE = {"start": {"leagues": ("maze",), "placements": ROLE_PLACEMENTS}}
FIELD_KINDS = ("text", "number", "tick", "choice", "rings")
#: Where a field kind applies, as :data:`EFFECT_SCOPE` (the cognitive target's rings are Maze only).
FIELD_SCOPE = {"rings": {"leagues": ("maze",), "placements": PLACEMENTS}}
ICON_KINDS = ("svg", "png", "text")
BUILTIN_SOURCE = "builtin"

MAX_TEXT, MAX_LIST, MAX_FIELDS = 200, 64, 24
MAX_RINGS, MAX_RING_COLOURS = 6, 6
#: A map holds a copy of every type of its stage, and a save carries about 2.6 MB.
MAX_OPTION_ICONS = 128 * 1024
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,59}$")
_COLOUR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class ElementTypeError(ValueError):
    """The element type breaks the schema; the message is a plain sentence."""


def _text(value, what, *, empty=False, limit=MAX_TEXT):
    if not isinstance(value, str) or len(value) > limit or (not value and not empty):
        raise ElementTypeError(f"{what} must be text of at most {limit} characters.")
    return value


def _scalar(value) -> bool:
    return value is None or (
        isinstance(value, (bool, int, float, str))
        and (not isinstance(value, str) or len(value) <= MAX_TEXT)
        and (not isinstance(value, float) or math.isfinite(value))
    )


def _number(value, what):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        raise ElementTypeError(f"{what} must be a number.")
    return value


def _icon(value, where):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("kind") not in ICON_KINDS:
        raise ElementTypeError(f"{where}: the icon is svg, png or text.")
    if value["kind"] == "text":
        return {"kind": "text", "value": _text(value.get("value"), f"{where}: the icon")}
    # An uploaded icon is drawn on the map: it is checked again here, whatever file it came from.
    size = 2 * MAX_BYTES  # a data URI is a third larger than its file
    text = _text(value.get("value"), f"{where}: the icon", limit=size)
    try:
        return validate_icon({"kind": value["kind"], "value": text})
    except IconError as error:
        raise ElementTypeError(f"{where}: {error}") from None


def _link(value, where):
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("input"), str) or not value["input"]:
        raise ElementTypeError(f"{where}: a link needs the id of a rule set input.")
    values = value.get("values") or {}
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and _scalar(v) for k, v in values.items()
    ):
        raise ElementTypeError(f"{where}: the values a link fixes must be plain values by field.")
    _text(value["input"], f"{where}: the input", limit=60)
    return {"input": value["input"], "values": dict(sorted(values.items()))}


def _effects(value, where):
    raw = {} if value is None else value
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, bool) for k, v in raw.items()
    ):
        raise ElementTypeError(f"{where}: effects are yes or no by name.")
    return {**dict.fromkeys(EFFECTS, False), **dict(sorted(raw.items()))}


def in_scope(scope: dict, name: str, league: str, placement: str, *, any_league=False) -> bool:
    """Whether the effect, role or field kind ``name`` applies to a type of ``league`` and
    ``placement`` under ``scope`` (:data:`EFFECT_SCOPE`, :data:`ROLE_SCOPE` or :data:`FIELD_SCOPE`); a
    name with no entry applies anywhere, ``any_league``: a type of no league is in scope."""
    one = scope.get(name)
    if one is None:
        return True
    leagues_ok = league in one["leagues"] or (any_league and league == "")
    return leagues_ok and placement in one["placements"]


def for_league(scope: dict, names, league: str, *, any_league=False) -> list[str]:
    """The ``names`` that apply to a type of ``league`` on some placement, in order: what its form offers."""
    return [
        n
        for n in names
        if n not in scope or league in scope[n]["leagues"] or (any_league and league == "")
    ]


_WHERE = {
    "icon": "as an icon",
    "fill": "as a fill",
    "wall": "on a tile edge",
    "corner": "in a corner",
}


#: Why an effect or role is off on the other placements, by the placements it is limited to.
_ONLY = {
    WHOLE_TILE: gettext_noop("Only for a type placed as an icon or as a fill."),
    ("wall",): gettext_noop("Only for a type placed on a tile edge."),
}


def scope_where(name: str, scope: dict) -> str:
    """The placements ``name`` is limited to, as words ("on a tile edge"); empty: no limit."""
    placements = scope.get(name, {}).get("placements", PLACEMENTS)
    return "" if len(placements) == len(PLACEMENTS) else " or ".join(_WHERE[p] for p in placements)


def effects_for(league: str) -> list[dict]:
    """The effects a type of ``league`` may have, as the forms offer them: ``name``, ``label``,
    ``hint``, and ``placements`` (the placements it is valid on, space separated; empty: any) with
    ``reason`` (why it is off elsewhere)."""
    found = []
    for name in for_league(EFFECT_SCOPE, EFFECTS, league):
        label, hint = EFFECTS[name], EFFECT_HINTS[name]
        where = _placements_of(name, EFFECT_SCOPE)
        found.append({"name": name, "label": _(label), "hint": _(hint), **where})
    return found


def roles_for(league: str) -> list[dict]:
    """The roles a type of ``league`` may carry, as :func:`effects_for` for the effects, with the
    ``title`` (the role in one word) for the hint."""
    found = []
    for name in for_league(ROLE_SCOPE, ROLES, league, any_league=True):
        label, title = ROLES[name], ROLE_TITLES[name]
        where = _placements_of(name, ROLE_SCOPE)
        found.append({"name": name, "label": _(label), "title": _(title), **where})
    return found


def _placements_of(name: str, scope: dict) -> dict:
    placements = scope.get(name, {}).get("placements", PLACEMENTS)
    if len(placements) == len(PLACEMENTS):
        return {"placements": "", "reason": ""}
    reason = _ONLY[placements]
    return {"placements": " ".join(placements), "reason": _(reason)}


def _effects_in_scope(effects, league, placement, where):
    for name, on in effects.items():
        if on and not in_scope(EFFECT_SCOPE, name, league, placement):
            leagues = " or ".join(f"{lg.capitalize()}" for lg in EFFECT_SCOPE[name]["leagues"])
            there = scope_where(name, EFFECT_SCOPE)
            raise ElementTypeError(
                f"{where}: {EFFECTS[name]} is for a {leagues} type"
                f"{' placed ' + there if there else ''}."
            )


def _role(value, league, placement, where):
    role = _text(value or "", f"{where}: the role", empty=True, limit=60)
    if role in ROLES and not in_scope(ROLE_SCOPE, role, league, placement, any_league=True):
        raise ElementTypeError(
            f"{where}: a {role} sits on a whole tile (icon or fill placement) of a Maze map."
        )
    return role


def _rings(value, where):
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("colours"), dict)
        or not isinstance(value.get("states"), dict)
        or not value["colours"]
    ):
        raise ElementTypeError(f"{where}: rings need colours and states to read a state from.")
    colours = {str(k): int(_number(v, where)) for k, v in value["colours"].items()}
    states = {str(k): int(_number(v, where)) for k, v in value["states"].items()}
    count = int(_number(value.get("count", 5), where))
    # a builder page lists every pattern: colours ** count of them
    if not 0 < count <= MAX_RINGS or len(colours) > MAX_RING_COLOURS:
        raise ElementTypeError(f"{where}: at most {MAX_RINGS} rings of {MAX_RING_COLOURS} colours.")
    return {
        "colours": colours,
        "states": states,
        "other": _text(value.get("other", ""), f"{where}: other", empty=True),
        "count": count,
    }


def _field(raw, n, type_id):
    where = f"Type {type_id}: field {n}"
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("key"), str)
        or not _ID.match(raw["key"])
    ):
        raise ElementTypeError(f"{where} needs a key that is a plain word.")
    kind = raw.get("kind")
    if not isinstance(kind, str) or not kind:
        raise ElementTypeError(f"{where} needs a kind.")
    out = {
        "key": raw["key"],
        "label": _text(raw.get("label", raw["key"]), f"{where}: the label"),
        "kind": kind,
        "show_on_map": bool(raw.get("show_on_map")),
    }
    if kind == "choice":
        options = raw.get("options")
        if (
            not isinstance(options, list)
            or not options
            or len(options) > MAX_LIST
            or not all(isinstance(o, str) and o for o in options)
        ):
            raise ElementTypeError(f"{where}: a choice needs a short list of options.")
        out["options"] = list(options)
    elif kind == "number":
        for bound in ("min", "max"):
            if raw.get(bound) is not None:
                out[bound] = _number(raw[bound], f"{where}: {bound}")
    elif kind == "rings":
        out["rings"] = _rings(raw.get("rings"), where)
        if raw.get("decides") is not None:
            out["decides"] = _text(raw["decides"], f"{where}: decides", limit=60)
    elif kind not in FIELD_KINDS:  # a kind this site lacks is kept as it is, shown read only
        out.update({k: v for k, v in raw.items() if k not in out and _scalar(v)})
    return out


def _option_icon(value, where):
    if isinstance(value, dict) and value.get("kind") == "rings":
        total = value.get("sum")
        if total != "other":
            total = int(_number(total, f"{where}: the ring total"))
        return {"kind": "rings", "sum": total}
    return _icon(value, where)


def _option(raw, n, type_id):
    where = f"Type {type_id}: option {n}"
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not _ID.match(raw["id"]):
        raise ElementTypeError(f"{where} needs an id that is a plain word.")
    values = raw.get("values") or {}
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and len(v) <= MAX_TEXT for k, v in values.items()
    ):
        raise ElementTypeError(f"{where}: its values must be text by field.")
    return {
        "id": raw["id"],
        "name": _text(raw.get("name"), f"{where}: the name"),
        "values": dict(sorted(values.items())),
        "none": bool(raw.get("none")),
        "icon": _option_icon(raw.get("icon"), where),
    }


def _options(value, league, fields, type_id):
    where = f"Type {type_id}"
    raw = [] if value is None else value
    if not isinstance(raw, list) or len(raw) > MAX_LIST:
        raise ElementTypeError(f"{where}: options must be a list of at most {MAX_LIST}.")
    out = [_option(o, n, type_id) for n, o in enumerate(raw, 1)]
    if out and league == "line":
        raise ElementTypeError(f"{where}: options are for a Maze type.")
    if len({o["id"] for o in out}) != len(out):
        raise ElementTypeError(f"{where}: two options have the same id.")
    if len({o["name"].casefold() for o in out}) != len(out):
        raise ElementTypeError(f"{where}: two options have the same name.")
    sums = [o["icon"]["sum"] for o in out if o["icon"] and o["icon"]["kind"] == "rings"]
    if len(set(sums)) != len(sums):
        raise ElementTypeError(f"{where}: two options have the same ring total.")
    if sums and not any(f["kind"] == "rings" for f in fields):
        raise ElementTypeError(f"{where}: an option with rings needs the rings.")
    if sum(len((o["icon"] or {}).get("value", "")) for o in out) > MAX_OPTION_ICONS:
        raise ElementTypeError(
            f"{where}: the icons of the options are larger than "
            f"{MAX_OPTION_ICONS // 1024} KB together."
        )
    return out


def validate_type(t) -> dict:
    """``t`` as a canonical element type, or :class:`ElementTypeError`. Unknown field kinds and
    effects are kept; the placement, link and shapes of the parts are checked."""
    if not isinstance(t, dict):
        raise ElementTypeError("An element type must be an object.")
    id_ = t.get("id")
    if not isinstance(id_, str) or not _ID.match(id_):
        raise ElementTypeError("An element type needs an id that is a plain word.")
    where = f"Type {id_}"
    if t.get("placement") not in PLACEMENTS:
        raise ElementTypeError(f"{where}: the placement must be one of {', '.join(PLACEMENTS)}.")
    league = t.get("league", "")
    if league not in LEAGUES:
        raise ElementTypeError(f"{where}: the league must be line or maze (or empty).")
    colour = t.get("colour", "#6b7280")
    if not isinstance(colour, str) or not _COLOUR.match(colour):
        raise ElementTypeError(f"{where}: the colour must look like #1a2b3c.")
    fields = t.get("fields") or []
    if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
        raise ElementTypeError(f"{where}: fields must be a list of at most {MAX_FIELDS}.")
    clean_fields = [_field(f, n, id_) for n, f in enumerate(fields, 1)]
    if len({f["key"] for f in clean_fields}) != len(clean_fields):
        raise ElementTypeError(f"{where}: two fields have the same key.")
    effects = _effects(t.get("effects"), where)
    _effects_in_scope(effects, league, t["placement"], where)
    if any(
        f["kind"] in FIELD_SCOPE
        and not in_scope(FIELD_SCOPE, f["kind"], league, t["placement"], any_league=True)
        for f in clean_fields
    ):
        raise ElementTypeError(f"{where}: the rings of a cognitive target are for a Maze type.")
    options = _options(t.get("options"), league, clean_fields, id_)
    return {
        **({"options": options} if options else {}),
        "id": id_,
        "name": _text(t.get("name"), f"{where}: the name"),
        "group": _text(t.get("group", ""), f"{where}: the group", empty=True),
        "league": league,
        "icon": _icon(t.get("icon"), where),
        "placement": t["placement"],
        "colour": colour.lower(),
        "role": _role(t.get("role"), league, t["placement"], where),
        "link": _link(t.get("link"), where),
        "effects": effects,
        "fields": clean_fields,
        "source": _text(t.get("source", ""), f"{where}: the source", empty=True),
        "hash": _text(t.get("hash", ""), f"{where}: the hash", empty=True, limit=64),
    }


def content_hash(t: dict) -> str:
    """A short hash of what a type is (everything but ``source`` and ``hash``): two copies with the
    same hash are the same type."""
    body = {k: v for k, v in validate_type(t).items() if k not in ("source", "hash")}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]


def effect(t: dict | None, name: str) -> bool:
    """Whether the type ``t`` (None: no type) has the effect ``name``."""
    return bool(((t or {}).get("effects") or {}).get(name))


def role_tiles(doc: dict, role: str) -> list[tuple[int, int, int]]:
    """The tiles ``(x, y, z)`` of the map document ``doc`` that hold an element of a type with
    ``role``, floor by floor, row by row (empty: none; several: the map has more than one)."""
    ids = {t["id"] for t in doc["types"] if t.get("role") == role}
    found = {tuple(e["tile"]) for e in doc["elements"] if e["type"] in ids}
    return sorted(found, key=lambda s: (s[2], s[1], s[0]))


#: The type every map holds and that cannot be deleted: the floor change (``attrs.to`` the target
#: floor; the same x, y there is its partner). The Maze start is a library type with a role (D86).
FLOOR_CHANGE = "floor_change"


def floor_links(doc: dict) -> dict[tuple[int, int, int], int]:
    """``{(x, y, z): floor}``: every tile that changes floor and the floor it leads to, the stored
    floor changes and their derived partners (a stored one wins over a partner)."""
    own = {tuple(e["tile"]): e["attrs"]["to"] for e in doc["elements"] if e["type"] == FLOOR_CHANGE}
    links = dict(own)
    for (x, y, z), to in own.items():
        links.setdefault((x, y, to), z)
    return links


BUILTIN_TYPES: dict[str, dict] = {
    FLOOR_CHANGE: validate_type(
        {
            "id": FLOOR_CHANGE,
            "name": "Floor change",
            "placement": "icon",
            "colour": "#7c3aed",
            "fields": [{"key": "to", "label": "To floor", "kind": "number", "min": 0}],
            "source": BUILTIN_SOURCE,
        }
    ),
}
