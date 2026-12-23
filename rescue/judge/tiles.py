"""The arrangement of the judge screen (version 4): the size of each device's screen, the fixed tiles of each
page, the size limits of every kind of tile and the check of a screen's arrangements.

A page has one arrangement per device (``land``, ``port``, ``phone``): a list of tiles
``{"ref", "x", "y", "w", "h"}`` in pixels of the device's reference screen, the origin at the top left of its
tile area. ``ref`` is ``f:<fixed id>``, ``b:<block id>`` or ``g:<group id>``. Limits are ``[w, h]`` in
pixels; the browser reads the same tables from ``bundle["tiles"]`` (:func:`bundle_part`). A version 3
screen placed tiles on a 12-column grid of 56 px rows; :func:`cell_rect` says where a cell lies in pixels
and :func:`rescue.judge.layouts.cells_to_px` converts such an arrangement.
"""

from __future__ import annotations

from collections.abc import Callable

#: The width of each device's tile area, px (the screen's width less its padding: ``review_fit.SCREEN``).
WIDTH = {"land": 1016, "port": 760, "phone": 382}
#: The height of the tile area of the Start and Scoring pages, px.
HEIGHT = {"land": 760, "port": 1144, "phone": 1784}
#: The height of the Review page's scoring zone, one device screen (D134): what the judge sees above the fold
#: with the page's header and the Next button. A phone may scroll, so it keeps the full height. The signing
#: section below the fold is not a tile and is not placed.
REVIEW_HEIGHT = {"land": 568, "port": 888, "phone": 1784}
#: Editing snaps to this many px (Alt: free).
SNAP = 8
#: The gap between grid cells in a version 3 screen, and the height of a row of it.
GAP, ROW = 8, 56
COLS = 12
DEVICES = tuple(WIDTH)
PAGES = ("start", "scoring", "review")
DEVICE_NAMES = {"land": "Tablet landscape", "port": "Tablet portrait", "phone": "Phone"}
PAGE_NAMES = {"start": "Start", "scoring": "Scoring", "review": "Review and sign"}


def _col(device: str) -> float:
    return (WIDTH[device] - (COLS - 1) * GAP) / COLS


def cell_rect(device: str, x: int, y: int, w: int, h: int) -> dict:
    """Where the cells ``x, y, w, h`` of a version 3 grid lie on ``device``, in px."""
    col = _col(device)
    return {
        "x": round(x * (col + GAP)),
        "y": y * (ROW + GAP),
        "w": round(w * col + (w - 1) * GAP),
        "h": h * ROW + (h - 1) * GAP,
    }


def wpx(cells: int) -> int:
    """A width of ``cells`` columns of the landscape grid, rounded down to the 8 px snap (the limits' unit)."""
    return (cells * (WIDTH["land"] + GAP) // COLS - GAP) // SNAP * SNAP


def hpx(cells: int) -> int:
    return 64 * cells - 8


#: The heading of a group (one line) with the gap below it, px: part of a group's default height.
HEADING = 32


def height_of(page: str, device: str) -> int:
    """The height of the tile area of ``page`` on ``device``."""
    return (REVIEW_HEIGHT if page == "review" else HEIGHT)[device]


#: The fixed tiles of each page. Every arrangement holds each exactly once (``optional`` ones: at most once);
#: they move and resize, only an optional one can be removed. Limits
#: are written in cells (a width of 3 is 3 columns, a height of 2 is 2 rows of the version 3 grid) and
#: turned into px below.
_FIXED_CELLS = {
    "st_clock": {
        "page": "start",
        "name": "Run clock",
        "why": "The judge starts the clock; once started it cannot be paused or reset. The limit comes from the Time input of the rules, so no screen sets it.",
        "min": [3, 2],
        "max": [12, 6],
        "def": [4, 5],
    },
    "st_name": {
        "page": "start",
        "name": "Team name",
        "why": "The judge confirms the name before the run. A check that is not correct blocks the run for everybody.",
        "min": [2, 1],
        "max": [12, 12],
        "def": [4, 4],
    },
    "st_team_photo": {
        "page": "start",
        "name": "Team photo",
        "why": "The judge confirms the team is the one in the photo. Remove it and no judge is asked about this photo; it comes back from the list above the preview.",
        "min": [2, 1],
        "max": [12, 12],
        "def": [4, 4],
        "optional": True,
    },
    "st_robot_photo": {
        "page": "start",
        "name": "Robot photo",
        "why": "The judge confirms the robot is the one in the photo. Remove it and no judge is asked about this photo; it comes back from the list above the preview.",
        "min": [2, 1],
        "max": [12, 12],
        "def": [4, 4],
        "optional": True,
    },
    "st_inspection": {
        "page": "start",
        "name": "Inspection",
        "why": "The inspection desk's result, as the tournament set it up. A blocking result stops the run for everybody.",
        "min": [2, 1],
        "max": [12, 12],
        "def": [4, 4],
    },
    "st_actions": {
        "page": "start",
        "name": "No show and Advance",
        "why": "No show scores 0 and locks the run. Advance makes the run count as showed up and opens the Scoring page.",
        "min": [3, 2],
        "max": [12, 4],
        "def": [4, 3],
    },
    "sc_clock": {
        "page": "scoring",
        "name": "Run clock",
        "why": "The judge starts the clock; once started it cannot be paused or reset. The limit comes from the Time input of the rules, so no screen sets it.",
        "min": [3, 1],
        "max": [12, 3],
        "def": [4, 2],
    },
    "sc_stretches": {
        "page": "scoring",
        "name": "Stretches",
        "why": "The numbers of the route's stretches: a tap shows that stretch's entries and frames it on the map, so a forgotten entry can be corrected. A missing one is added below the clock; it moves and resizes on its own like the clock. Line screens only.",
        "min": [3, 1],
        "max": [12, 3],
        "def": [4, 2],
        "line": True,
    },
    "sc_map": {
        "page": "scoring",
        "name": "Map",
        "why": "The judge taps what the robot passed right on the map, so those elements are never repeated as blocks. The map viewer is part of every Line and Maze scoring screen. Resize it freely: the map is drawn as large as fits, keeping its shape.",
        "min": [4, 1],
        "max": [12, 12],
        "def": [8, 7],
    },
    "sc_runctl": {
        "page": "scoring",
        "name": "Undo, Redo, End of run",
        "why": "Undo names the last change. End of run is the only way to end a run early. Review and sign opens the Review page.",
        "min": [4, 2],
        "max": [12, 3],
        "def": [8, 2],
    },
    "rv_list": {
        "page": "review",
        "name": "What was scored",
        "why": "Lists what was entered, in the order of the Scoring page, each group with an Edit button. It lists in columns where it is wide; when a map holds more than fits, a tablet shows the list smaller and a phone's tile grows.",
        "min": [4, 5],
        "max": [12, 12],
        "def": [8, 9],
    },
    "rv_score": {
        "page": "review",
        "name": "Score and breakdown",
        "why": "The server's number and its breakdown, shown to the judge before anyone signs.",
        "min": [4, 4],
        "max": [12, 9],
        "def": [4, 9],
    },
}

#: The limits of a block's tile by its kind, in cells.
_KINDS_CELLS = {
    "counter": {"min": [3, 2], "max": [12, 4], "def": [4, 3]},
    "yesno": {"min": [3, 2], "max": [12, 4], "def": [4, 2]},
    "list": {"min": [3, 3], "max": [12, 6], "def": [4, 4]},
    "checkbox": {"min": [2, 1], "max": [12, 2], "def": [4, 1]},
    "text": {"min": [2, 1], "max": [12, 3], "def": [4, 1]},
    "button": {"min": [2, 1], "max": [12, 2], "def": [3, 1]},
}


def _px(lim: dict) -> dict:
    """``lim`` (``min``, ``max``, ``def`` in cells) in px; the other keys stay."""
    return {
        **{k: v for k, v in lim.items() if k not in ("min", "max", "def")},
        **{k: [wpx(lim[k][0]), hpx(lim[k][1])] for k in ("min", "max", "def")},
    }


FIXED = {ident: _px(f) for ident, f in _FIXED_CELLS.items()}
KINDS = {kind: _px(lim) for kind, lim in _KINDS_CELLS.items()}


def fixed_of(page: str, stretches: bool = False) -> list[str]:
    """The fixed tile ids ``page`` must hold, in the order the table lists them. The Stretches tile (``"line"``)
    belongs to the screens of Line stages and templates, and only to them."""
    return [
        ident
        for ident, f in FIXED.items()
        if f["page"] == page and not f.get("optional") and (stretches or not f.get("line"))
    ]


def group_limits_cells(group: dict, kinds: dict[str, str], repeat: str | None = None) -> dict:
    """The limits of a group's tile in cells: tall enough for every member at its smallest (``kinds``: block
    id -> kind), plus a row for the heading of a group the Run flow draws once per stretch or per tile
    (``repeat``: :func:`rescue.judge.flows.repeat_of`)."""
    height = 1 if repeat in ("stretch", "tile") else 0
    height += sum(_KINDS_CELLS[kinds[m]]["min"][1] for m in group.get("members", []) if m in kinds)
    height = min(max(height, 2), 12)
    return {"min": [3, height], "max": [12, 12], "def": [4, height]}


def group_limits(group: dict, kinds: dict[str, str], repeat: str | None = None) -> dict:
    """The limits of a group's tile in px. As wide as its widest member needs at least; how tall depends on how
    wide it is (the blocks flow in rows, so a wide group is shorter), which only the browser can measure: the
    server holds just the least height of any tile, and the designer holds a group to the measured height at
    its width. The default size stacks the members under a heading (``repeat``: the Run flow draws it once per
    stretch or per tile)."""
    members = [KINDS[kinds[m]] for m in group.get("members", []) if m in kinds]
    stacked = HEADING if repeat in ("stretch", "tile") or len(members) > 1 else 0
    stacked += sum(k["min"][1] for k in members) + GAP * max(len(members) - 1, 0)
    width = max([wpx(3), *(k["min"][0] for k in members)])
    return {
        "min": [width, hpx(1)],
        "max": [WIDTH["land"], HEIGHT["land"]],
        "def": [max(width, wpx(4)), min(max(stacked, hpx(2)), HEIGHT["land"])],
    }


def _limits(ref: str, blocks, groups, repeats, fixed, kinds, group_limits_of) -> dict | None:
    kind, _, ident = ref.partition(":")
    if kind == "f":
        return fixed.get(ident)
    if kind == "b":
        block = next((b for b in blocks if b["id"] == ident), None)
        return kinds[block["kind"]] if block else None
    if kind == "g":
        group = next((g for g in groups if g["id"] == ident), None)
        kind_of = {b["id"]: b["kind"] for b in blocks}
        return group_limits_of(group, kind_of, (repeats or {}).get(ident)) if group else None
    return None


def limits(
    ref: str, blocks: list[dict], groups: list[dict], repeats: dict | None = None
) -> dict | None:
    """The limits of the tile ``ref`` in px (None when it names nothing); ``repeats``: group id -> how
    often the Run flow draws it."""
    return _limits(ref, blocks, groups, repeats, FIXED, KINDS, group_limits)


def limits_cells(
    ref: str, blocks: list[dict], groups: list[dict], repeats: dict | None = None
) -> dict | None:
    """:func:`limits` in cells (the default arrangement of a version 1 screen is laid out on the grid)."""
    return _limits(ref, blocks, groups, repeats, _FIXED_CELLS, _KINDS_CELLS, group_limits_cells)


def bundle_part() -> dict:
    """What the browser reads as ``bundle["tiles"]``."""
    return {
        "grid": {
            "width": dict(WIDTH),
            "height": dict(HEIGHT),
            "review_height": dict(REVIEW_HEIGHT),
        },
        "fixed": FIXED,
        "kinds": KINDS,
    }


def overlap(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["w"]
        and b["x"] < a["x"] + a["w"]
        and a["y"] < b["y"] + b["h"]
        and b["y"] < a["y"] + a["h"]
    )


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def problem(
    layouts,
    blocks: list[dict],
    groups: list[dict],
    repeats: dict | None = None,
    sizes: bool = True,
    stretches: bool | None = None,
    exclusive: Callable[[str, str], bool] | None = None,
) -> str | None:
    """Why ``layouts`` is not a usable arrangement of the screen (a plain sentence), or None. The
    blocks and groups are already checked. ``exclusive(a, b)``: the groups ``a`` and ``b`` never show
    together, so their tiles may overlap."""
    if not isinstance(layouts, dict) or not layouts.keys() <= set(PAGES):
        return "The arrangements of the judge screen are malformed."
    grouped = {m for g in groups for m in g.get("members", [])}
    by_id = {"b": {b["id"] for b in blocks}, "g": {g["id"] for g in groups}}
    for page in PAGES:
        devices = layouts.get(page, {})
        if not isinstance(devices, dict) or not devices.keys() <= set(DEVICES):
            return f"The arrangement of the {PAGE_NAMES[page]} page is malformed."
        if "land" not in devices:
            return f"The {PAGE_NAMES[page]} page has no arrangement for {DEVICE_NAMES['land']}."
        for device, tiles in devices.items():
            where = f"{PAGE_NAMES[page]} page, {DEVICE_NAMES[device]}"
            found = _check_arrangement(
                tiles,
                page,
                device,
                where,
                by_id,
                grouped,
                blocks,
                groups,
                repeats,
                sizes,
                stretches,
                exclusive,
            )
            if found:
                return found
    return None


def _check_arrangement(
    tiles, page, device, where, by_id, grouped, blocks, groups, repeats, sizes, stretches, exclusive
):
    if not isinstance(tiles, list):
        return f"The arrangement of the {where} is malformed."
    placed: list[dict] = []
    seen: set[str] = set()
    for t in tiles:
        if (
            not isinstance(t, dict)
            or not isinstance(t.get("ref"), str)
            or not all(_is_int(t.get(k)) for k in ("x", "y", "w", "h"))
        ):
            return f"A tile of the {where} is malformed."
        ref = t["ref"]
        if ref in seen:
            return f"“{ref}” is placed twice on the {where}."
        seen.add(ref)
        kind, _, ident = ref.partition(":")
        if kind == "f":
            if (
                ident not in FIXED
                or FIXED[ident]["page"] != page
                or (FIXED[ident].get("line") and stretches is False)
            ):
                return f"The {where} has a tile “{ref}” that does not belong on it."
        elif kind in by_id and ident in by_id[kind]:
            if kind == "b" and ident in grouped:
                return f"The block “{ident}” is in a group, so only its group is placed ({where})."
        else:
            return f"The {where} places “{ref}”, which does not exist."
        if t["x"] < 0 or t["y"] < 0 or t["w"] < 1 or t["h"] < 1:
            return f"The tile “{ref}” of the {where} is outside the screen."
        if t["x"] + t["w"] > WIDTH[device] or t["y"] + t["h"] > height_of(page, device):
            return f"The tile “{ref}” of the {where} is outside the screen."
        for other in placed if sizes else []:
            if overlap(t, other) and not (
                exclusive
                and ref.startswith("g:")
                and other["ref"].startswith("g:")
                and exclusive(ref[2:], other["ref"][2:])
            ):
                return f"The tiles “{ref}” and “{other['ref']}” overlap on the {where}."
        lim = limits(ref, blocks, groups, repeats)
        if not sizes:  # the shape only: what a tile may measure depends on the Run flow
            placed.append(t)
            continue
        if (
            not lim["min"][0] <= t["w"] <= lim["max"][0]
            or not lim["min"][1] <= t["h"] <= lim["max"][1]
        ):
            return (
                f"The tile “{ref}” of the {where} is {t['w']} by {t['h']}; it can be "
                f"{lim['min'][0]} to {lim['max'][0]} px wide and "
                f"{lim['min'][1]} to {lim['max'][1]} px tall."
            )
        placed.append(t)
    for ident in fixed_of(page, stretches is True):
        if f"f:{ident}" not in seen:
            return f"The {where} is missing the tile “{FIXED[ident]['name']}”, which cannot be removed."
    return None
