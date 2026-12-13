"""Bridge between a map document (:mod:`rescue.maps.format`, version 2) and the shape the CURRENT
browser builders (``static/js/rescue_map_*.js``, ``rescue_line_*.js``) read and write.

INTERNAL, TEMPORARY: delete when the editor core of round 8 (slice C1) replaces those builders. The
builders know the version 1 document (Maze ``tiles`` with ``stairs_to``, elements on an ``edge``,
Line tiles with path fields, designs with ``attrs`` and ``drawing``) and element types in the old
shape (``place``, ``store``, ``scored_by``, ``attributes``, ``flags``). Nothing else may learn this.

* :func:`to_old` is the document as the builders load it; :func:`old_types` the palette they draw.
* :func:`from_old` turns what a builder posts back into a version 2 document on top of the stored
  one (``base``): what the builders cannot express (holes, types, a Line map's floor changes, the
  marks of a design they do not know) is kept from ``base``. A version 2 document passes through.

The bridge drops what version 2 can say and the old builders cannot: corner placements, holes and Line
floor changes are neither drawn nor editable there, only kept.
"""

from __future__ import annotations

import copy

from rescue.elements import schema
from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format

OLD_VERSION = 1
NO_PATH = {
    "index": [],
    "next": [],
    "next_dir": [],
    "level_up": None,
    "level_down": None,
    "evac_entrance": None,
    "evac_exit": None,
}
STATES = ["harmed", "stable", "unharmed"]


# --- types ----------------------------------------------------------------------------------


def _attribute(field: dict) -> dict:
    out = {"key": field["key"], "label": field["label"], "kind": field["kind"], "source": "map"}
    for key in ("options", "min", "max", "rings", "decides"):
        if key in field:
            out[key] = field[key]
    if field["key"] == "count":
        out["weights"] = True
    return out


def old_type(t: dict) -> dict:
    """The type ``t`` in the shape the old builders draw their palette and inspector from."""
    placement = t["placement"]
    fields = [_attribute(f) for f in t["fields"]]
    link = t["link"]
    if t["id"] == schema.START:
        kind = "start"
    elif placement == "wall":
        kind = "victim"
    elif any(f["key"] == "count" for f in t["fields"]):
        kind = "count"
    else:
        kind = "flag"
    if placement == "wall":
        state = [f for f in t["fields"] if f["kind"] == "rings" and f.get("decides") == "state"]
        if state:
            options = [*state[0]["rings"]["states"], state[0]["rings"]["other"]]
            fields.append(
                {
                    "key": "state",
                    "label": "State",
                    "kind": "choice",
                    "source": "rings",
                    "options": options,
                }
            )
        elif "state" not in (link or {}).get("values", {}) and link:
            fields.insert(
                0,
                {
                    "key": "state",
                    "label": "State",
                    "kind": "choice",
                    "source": "map",
                    "options": STATES,
                },
            )
        fields.append(
            {
                "key": "tile_kind",
                "label": "Linear or floating",
                "kind": "computed",
                "source": "computed:tile_kind",
            }
        )
    text = (t["icon"] or {}).get("value") if (t["icon"] or {}).get("kind") == "text" else ""
    flags = {"no_entry": True, "virtual_wall": True} if schema.effect(t, "no_entry") else {}
    if t["id"] == schema.START:
        flags = {"virtual_wall": True}
    return {
        **({"glyph": text} if text else {}),
        "id": t["id"],
        "name": t["name"],
        "symbol": "".join(c for c in t["name"].upper() if c.isalnum())[:3] or t["id"][:3].upper(),
        "colour": t["colour"],
        "place": "edge" if placement == "wall" else "tile",
        "builtin": t["source"] == schema.BUILTIN_SOURCE,
        "store": {"kind": kind},
        "scored_by": link,
        "enter": "map" if link else None,
        "attributes": fields,
        "flags": flags,
    }


def old_types(types: list[dict]) -> list[dict]:
    """The palette of ``types`` for the old builders: the floor change is the Tile tool's (a stair)."""
    return [old_type(t) for t in types if t["id"] != schema.FLOOR_CHANGE]


# --- to the old shape -----------------------------------------------------------------------


def _old_design(design: dict) -> dict:
    out = {
        "image": design["image"],
        "paths": design["paths"],
        "attrs": {link["input"].removeprefix("in_"): link["count"] for link in design["links"]},
        "zone": design["zone"],
        **({"goal": True} if design.get("goal") or design["role"] == "end" else {}),
        **({"name": design["name"]} if design["name"] else {}),
    }
    if design["shapes"]:
        out["drawing"] = {"size_mm": 300, "strokes": design["shapes"]}
    return out


def to_old(doc: dict) -> dict:
    """``doc`` as the old builders load it (a deep copy; the stored document is untouched)."""
    out = copy.deepcopy(doc)
    out["version"] = OLD_VERSION
    out.pop("types", None)
    out.pop("holes", None)
    floor_changes = [e for e in out["elements"] if e["type"] == schema.FLOOR_CHANGE]
    out["elements"] = [
        {
            **{k: v for k, v in e.items() if k != "wall"},
            **({"edge": e["wall"]} if "wall" in e else {}),
        }
        for e in out["elements"]
        if e["type"] != schema.FLOOR_CHANGE and "corner" not in e
    ]
    if out["league"] == "maze":
        out["tiles"] = [
            {"x": e["tile"][0], "y": e["tile"][1], "z": e["tile"][2], "stairs_to": e["attrs"]["to"]}
            for e in floor_changes
        ]
    else:
        out["tile_set"]["designs"] = {
            k: _old_design(v) for k, v in out["tile_set"]["designs"].items()
        }
        out["tiles"] = [
            {
                "x": t["x"],
                "y": t["y"],
                "z": t["z"],
                "design": t["design"],
                "rotation": t["rotation"],
                **NO_PATH,
            }
            for t in out["tiles"]
        ]
    return out


# --- from the old shape ---------------------------------------------------------------------


def _new_design(design: dict) -> dict:
    out = {k: v for k, v in design.items() if k not in ("attrs", "drawing")}
    if "links" not in design:
        out["links"] = [
            {"input": f"in_{kind}", "count": n} for kind, n in (design.get("attrs") or {}).items()
        ]
    if "shapes" not in design and design.get("drawing"):
        out["shapes"] = design["drawing"].get("strokes", [])
    return out


def _types_for(old: dict, base: dict) -> list[dict]:
    """The base's types plus the seed type of every type id the posted elements use that it lacks."""
    have = {t["id"] for t in base["types"]}
    seeds = seed_types(old["league"])
    used = {e.get("type") for e in old.get("elements", []) if isinstance(e, dict)}
    return [*base["types"], *(seeds[i] for i in sorted(used - have) if i in seeds)]


def from_old(old, base: dict) -> dict:
    """What an old builder posted as a document of version 2 (unchecked: :func:`rescue.maps.format.
    read` does that), on top of ``base``, the stored document. Anything that is not a version 1
    document passes through unchanged."""
    if not isinstance(old, dict) or old.get("version") != OLD_VERSION:
        return old
    new = {
        **copy.deepcopy(base),
        **{k: v for k, v in old.items() if k not in ("tiles", "elements")},
    }
    new["version"] = map_format.VERSION
    new["types"] = _types_for(old, base)
    elements = [e for e in old.get("elements") or [] if isinstance(e, dict)]
    kept = [e for e in base["elements"] if "corner" in e]  # what the old builders cannot show
    new["elements"] = [
        {
            **{k: v for k, v in e.items() if k != "edge"},
            **({"wall": e["edge"]} if e.get("edge") else {}),
        }
        for e in elements
    ]
    tiles = [t for t in old.get("tiles") or [] if isinstance(t, dict)]
    if old.get("league") == "maze":
        new["elements"] += [
            {
                "id": f"floor_change@{t.get('x')},{t.get('y')},{t.get('z')}#0",
                "type": schema.FLOOR_CHANGE,
                "tile": [t.get("x"), t.get("y"), t.get("z")],
                "attrs": {"to": t.get("stairs_to")},
            }
            for t in tiles
        ]
    else:
        new["elements"] += [e for e in base["elements"] if e["type"] == schema.FLOOR_CHANGE]
        designs = (old.get("tile_set") or {}).get("designs")
        if isinstance(designs, dict):
            new["tile_set"] = {
                **old["tile_set"],
                "designs": {
                    k: _new_design(v) if isinstance(v, dict) else v for k, v in designs.items()
                },
            }
        mirrored = {(t["x"], t["y"], t["z"]): t["mirror"] for t in base["tiles"]}
        new["tiles"] = [
            {
                **{k: t.get(k) for k in ("x", "y", "z", "design", "rotation")},
                "mirror": mirrored.get((t.get("x"), t.get("y"), t.get("z")), False),
            }
            for t in tiles
        ]
    new["elements"] += kept
    return new
