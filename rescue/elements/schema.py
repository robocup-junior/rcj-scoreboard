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
     "source": "library:cognitive" | "stage:12" | "builtin" | "", "hash": ""}

``link`` names the rule set input a placement feeds (``values``: the field values the type fixes);
None: a map-only type. ``effects`` are what the algorithms read (:data:`EFFECTS`); a name this site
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
from django.utils.translation import gettext_lazy, gettext_noop

from rescue.elements.icons_upload import MAX_BYTES, IconError, validate_icon

#: ``wall`` is "on a tile edge": the edge a Maze victim sits on is a wall, the edge a Line zone door
#: sits on is the door (D101); one stored placement, one concept, for both leagues.
PLACEMENTS = ("icon", "fill", "wall", "corner")
PLACEMENT_LABELS = {
    "icon": gettext_lazy("Icon in the middle of a tile"),
    "fill": gettext_lazy("Fills the whole tile"),
    "wall": gettext_lazy("On a tile edge"),
    "corner": gettext_lazy("In a corner of a tile"),
}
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
#: ``ends_stretch`` the Line route's and the Maze path's checkpoint.
EFFECT_SCOPE = {
    "no_entry": {"leagues": ("maze",), "placements": WHOLE_TILE},
    "ends_stretch": {"leagues": ("line", "maze"), "placements": PLACEMENTS},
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
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,59}$")
_COLOUR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class ElementTypeError(ValueError):
    """The element type breaks the schema; the message is a plain sentence."""


# Types are checked at import too (:data:`BUILTIN_TYPES`), when no translation is loaded yet: the
# helpers take a marked message and look it up only for an error.


def _text(value, message, *, empty=False, limit=MAX_TEXT, **words):
    if not isinstance(value, str) or len(value) > limit or (not value and not empty):
        raise ElementTypeError(_(message) % {"limit": limit, **words})
    return value


def _scalar(value) -> bool:
    return value is None or (
        isinstance(value, (bool, int, float, str))
        and (not isinstance(value, str) or len(value) <= MAX_TEXT)
        and (not isinstance(value, float) or math.isfinite(value))
    )


def _number(value, message, **words):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        raise ElementTypeError(_(message) % words)
    return value


def _icon(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("kind") not in ICON_KINDS:
        raise ElementTypeError(_("the icon is svg, png or text."))
    message = gettext_noop("the icon must be text of at most %(limit)s characters.")
    if value["kind"] == "text":
        return {"kind": "text", "value": _text(value.get("value"), message)}
    # An uploaded icon is drawn on the map: it is checked again here, whatever file it came from.
    size = 2 * MAX_BYTES  # a data URI is a third larger than its file
    text = _text(value.get("value"), message, limit=size)
    try:
        return validate_icon({"kind": value["kind"], "value": text})
    except IconError as error:
        raise ElementTypeError(str(error)) from None


def _link(value):
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("input"), str) or not value["input"]:
        raise ElementTypeError(_("a link needs the id of a rule set input."))
    values = value.get("values") or {}
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and _scalar(v) for k, v in values.items()
    ):
        raise ElementTypeError(_("the values a link fixes must be plain values by field."))
    _text(
        value["input"],
        gettext_noop("the input must be text of at most %(limit)s characters."),
        limit=60,
    )
    return {"input": value["input"], "values": dict(sorted(values.items()))}


def _effects(value):
    raw = {} if value is None else value
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, bool) for k, v in raw.items()
    ):
        raise ElementTypeError(_("effects are yes or no by name."))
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


#: What is said of an effect on a type it is not for: :data:`EFFECT_SCOPE` in words.
_EFFECT_IS_FOR = {
    "no_entry": gettext_noop(
        "%(effect)s is for a Maze type placed as an icon or as a fill.",
    ),
    "ends_stretch": gettext_noop("%(effect)s is for a Line or Maze type."),
    "zone_entrance": gettext_noop("%(effect)s is for a Line type placed on a tile edge."),
    "zone_exit": gettext_noop("%(effect)s is for a Line type placed on a tile edge."),
}
#: Why an effect or role is off on the other placements, by the placements it is limited to.
_ONLY = {
    WHOLE_TILE: gettext_noop("Only for a type placed as an icon or as a fill."),
    ("wall",): gettext_noop("Only for a type placed on a tile edge."),
}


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


def _effects_in_scope(effects, league, placement):
    for name, on in effects.items():
        if on and not in_scope(EFFECT_SCOPE, name, league, placement):
            message, label = _EFFECT_IS_FOR[name], EFFECTS[name]
            raise ElementTypeError(_(message) % {"effect": _(label)})


def _role(value, league, placement):
    role = _text(
        value or "",
        gettext_noop("the role must be text of at most %(limit)s characters."),
        empty=True,
        limit=60,
    )
    if role in ROLES and not in_scope(ROLE_SCOPE, role, league, placement, any_league=True):
        raise ElementTypeError(
            _("a %(role)s sits on a whole tile (icon or fill placement) of a Maze map.")
            % {"role": role}
        )
    return role


def _rings(value, n):
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("colours"), dict)
        or not isinstance(value.get("states"), dict)
        or not value["colours"]
    ):
        raise ElementTypeError(
            _("field %(number)s: rings need colours and states to read a state from.")
            % {"number": n}
        )
    not_a_number = gettext_noop("field %(number)s must be a number.")
    colours = {str(k): int(_number(v, not_a_number, number=n)) for k, v in value["colours"].items()}
    states = {str(k): int(_number(v, not_a_number, number=n)) for k, v in value["states"].items()}
    return {
        "colours": colours,
        "states": states,
        "other": _text(
            value.get("other", ""),
            gettext_noop(
                "field %(number)s: %(key)s must be text of at most %(limit)s characters.",
            ),
            empty=True,
            number=n,
            key="other",
        ),
        "count": int(_number(value.get("count", 5), not_a_number, number=n)),
    }


def _field(raw, n):
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("key"), str)
        or not _ID.match(raw["key"])
    ):
        raise ElementTypeError(
            _("field %(number)s needs a key that is a plain word.") % {"number": n}
        )
    kind = raw.get("kind")
    if not isinstance(kind, str) or not kind:
        raise ElementTypeError(_("field %(number)s needs a kind.") % {"number": n})
    out = {
        "key": raw["key"],
        "label": _text(
            raw.get("label", raw["key"]),
            gettext_noop(
                "field %(number)s: the label must be text of at most %(limit)s characters.",
            ),
            number=n,
        ),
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
            raise ElementTypeError(
                _("field %(number)s: a choice needs a short list of options.") % {"number": n}
            )
        out["options"] = list(options)
    elif kind == "number":
        for bound in ("min", "max"):
            if raw.get(bound) is not None:
                out[bound] = _number(
                    raw[bound],
                    gettext_noop("field %(number)s: %(key)s must be a number."),
                    number=n,
                    key=bound,
                )
    elif kind == "rings":
        out["rings"] = _rings(raw.get("rings"), n)
        if raw.get("decides") is not None:
            out["decides"] = _text(
                raw["decides"],
                gettext_noop(
                    "field %(number)s: %(key)s must be text of at most %(limit)s characters.",
                ),
                limit=60,
                number=n,
                key="decides",
            )
    elif kind not in FIELD_KINDS:  # a kind this site lacks is kept as it is, shown read only
        out.update({k: v for k, v in raw.items() if k not in out and _scalar(v)})
    return out


def validate_type(t) -> dict:
    """``t`` as a canonical element type, or :class:`ElementTypeError`. Unknown field kinds and
    effects are kept; the placement, link and shapes of the parts are checked."""
    if not isinstance(t, dict):
        raise ElementTypeError(_("An element type must be an object."))
    id_ = t.get("id")
    if not isinstance(id_, str) or not _ID.match(id_):
        raise ElementTypeError(_("An element type needs an id that is a plain word."))
    try:
        return _canonical(t, id_)
    except ElementTypeError as error:
        raise ElementTypeError(
            _("Type %(id)s: %(problem)s") % {"id": id_, "problem": error}
        ) from None


def _canonical(t: dict, id_: str) -> dict:
    """:func:`validate_type` of a type with a good id; an error does not name the type."""
    if t.get("placement") not in PLACEMENTS:
        raise ElementTypeError(
            _("the placement must be one of %(choices)s.") % {"choices": ", ".join(PLACEMENTS)}
        )
    league = t.get("league", "")
    if league not in LEAGUES:
        raise ElementTypeError(_("the league must be line or maze (or empty)."))
    colour = t.get("colour", "#6b7280")
    if not isinstance(colour, str) or not _COLOUR.match(colour):
        raise ElementTypeError(_("the colour must look like #1a2b3c."))
    fields = t.get("fields") or []
    if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
        raise ElementTypeError(
            _("fields must be a list of at most %(limit)s.") % {"limit": MAX_FIELDS}
        )
    clean_fields = [_field(f, n) for n, f in enumerate(fields, 1)]
    if len({f["key"] for f in clean_fields}) != len(clean_fields):
        raise ElementTypeError(_("two fields have the same key."))
    effects = _effects(t.get("effects"))
    _effects_in_scope(effects, league, t["placement"])
    if any(
        f["kind"] in FIELD_SCOPE
        and not in_scope(FIELD_SCOPE, f["kind"], league, t["placement"], any_league=True)
        for f in clean_fields
    ):
        raise ElementTypeError(_("the rings of a cognitive target are for a Maze type."))
    return {
        "id": id_,
        "name": _text(
            t.get("name"), gettext_noop("the name must be text of at most %(limit)s characters.")
        ),
        "group": _text(
            t.get("group", ""),
            gettext_noop("the group must be text of at most %(limit)s characters."),
            empty=True,
        ),
        "league": league,
        "icon": _icon(t.get("icon")),
        "placement": t["placement"],
        "colour": colour.lower(),
        "role": _role(t.get("role"), league, t["placement"]),
        "link": _link(t.get("link")),
        "effects": effects,
        "fields": clean_fields,
        "source": _text(
            t.get("source", ""),
            gettext_noop("the source must be text of at most %(limit)s characters."),
            empty=True,
        ),
        "hash": _text(
            t.get("hash", ""),
            gettext_noop("the hash must be text of at most %(limit)s characters."),
            empty=True,
            limit=64,
        ),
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
            "name": "Floor change",  # not translated: it stands in map files
            "placement": "icon",
            "colour": "#7c3aed",
            "fields": [
                {"key": "to", "label": "To floor", "kind": "number", "min": 0}  # not translated
            ],
            "source": BUILTIN_SOURCE,
        }
    ),
}
