"""The grid of the judge screen (version 2): its size per device, the fixed tiles of each page, the
size limits of every kind of tile and the check of a screen's arrangements.

A page has one arrangement per device (``land``, ``port``, ``phone``): a list of tiles
``{"ref", "x", "y", "w", "h"}`` on a 12-column grid. ``ref`` is ``f:<fixed id>``, ``b:<block id>``
or ``g:<group id>``. Limits are ``[w, h]``; the browser reads the same tables from
``bundle["tiles"]`` (:func:`bundle_part`).
"""

from __future__ import annotations

COLS = 12
#: Rows of the grid per device.
ROWS = {"land": 12, "port": 18, "phone": 28}
#: Rows of the Review page's scoring zone, one device screen (D134): what the judge sees above the fold
#: with the page's header and the Next button. A phone may scroll, so it keeps the full height. The
#: signing section below the fold is not a tile and is not placed.
REVIEW_ROWS = {"land": 8, "port": 14, "phone": 28}
DEVICES = tuple(ROWS)
PAGES = ("start", "scoring", "review")
DEVICE_NAMES = {"land": "Tablet landscape", "port": "Tablet portrait", "phone": "Phone"}
PAGE_NAMES = {"start": "Start", "scoring": "Scoring", "review": "Review and sign"}

#: The tiles every arrangement of a page holds exactly once; they can move and resize, never go.
FIXED = {
    "st_clock": {
        "page": "start",
        "name": "Run clock",
        "why": "The judge starts the clock; once started it cannot be paused or reset. The limit comes from the Time input of the rules, so no screen sets it.",
        "min": [3, 2],
        "max": [12, 3],
        "def": [4, 3],
    },
    "st_checks": {
        "page": "start",
        "name": "Checks before the run",
        "why": "Inspection, team name, robot photo and team photo follow the tournament's setup. A check that is not correct blocks the run for everybody.",
        "min": [4, 4],
        "max": [12, 10],
        "def": [8, 8],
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
        "min": [3, 2],
        "max": [12, 3],
        "def": [4, 2],
    },
    "sc_stretches": {
        "page": "scoring",
        "name": "Stretches",
        "why": "The numbers of the route's stretches: a tap shows that stretch's entries and frames it on the map, so a forgotten entry can be corrected. It sits right below the clock and is as wide as the clock; Line screens only.",
        "min": [3, 2],
        "max": [12, 3],
        "def": [4, 2],
        "line": True,
    },
    "sc_map": {
        "page": "scoring",
        "name": "Map",
        "why": "The judge taps what the robot passed right on the map, so those elements are never repeated as blocks. The map viewer is part of every Line and Maze scoring screen.",
        "min": [4, 4],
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
        "why": "Lists what was entered, in the order of the Scoring page, each group with an Edit button. It lists in columns where it is wide and scrolls inside itself when a map holds more than fits.",
        "min": [4, 5],
        "max": [12, 12],
        "def": [8, 8],
    },
    "rv_score": {
        "page": "review",
        "name": "Score and breakdown",
        "why": "The server's number and its breakdown, shown to the judge before anyone signs.",
        "min": [4, 4],
        "max": [12, 8],
        "def": [4, 8],
    },
}

#: The limits of a block's tile by its kind.
KINDS = {
    "counter": {"min": [3, 2], "max": [12, 4], "def": [4, 3]},
    "yesno": {"min": [3, 2], "max": [12, 4], "def": [4, 2]},
    "list": {"min": [3, 3], "max": [12, 6], "def": [4, 4]},
    "checkbox": {"min": [2, 1], "max": [12, 2], "def": [4, 1]},
    "text": {"min": [2, 1], "max": [12, 3], "def": [4, 1]},
    "button": {"min": [2, 1], "max": [12, 2], "def": [3, 1]},
}


def rows_of(page: str, device: str) -> int:
    """The rows of the grid of ``page`` on ``device``."""
    return (REVIEW_ROWS if page == "review" else ROWS)[device]


def fixed_of(page: str, stretches: bool = False) -> list[str]:
    """The fixed tile ids of ``page``, in the order the table lists them. The Stretches tile (``"line"``)
    belongs to a screen whose Run flow loops over the stretches of a Line map, and only to such a screen."""
    return [
        ident
        for ident, f in FIXED.items()
        if f["page"] == page and (stretches or not f.get("line"))
    ]


def group_limits(group: dict, kinds: dict[str, str], repeat: str | None = None) -> dict:
    """The limits of a group's tile: tall enough for every member at its smallest (``kinds``: block
    id -> kind), plus a row for the heading of a group the Run flow draws once per stretch or per tile
    (``repeat``: :func:`rescue.judge.flows.repeat_of`)."""
    height = 1 if repeat in ("stretch", "tile") else 0
    height += sum(KINDS[kinds[m]]["min"][1] for m in group.get("members", []) if m in kinds)
    height = min(max(height, 2), 12)
    return {"min": [3, height], "max": [12, 12], "def": [4, height]}


def limits(
    ref: str, blocks: list[dict], groups: list[dict], repeats: dict | None = None
) -> dict | None:
    """The limits of the tile ``ref`` (None when it names nothing); ``repeats``: group id -> how
    often the Run flow draws it."""
    kind, _, ident = ref.partition(":")
    if kind == "f":
        return FIXED.get(ident)
    if kind == "b":
        block = next((b for b in blocks if b["id"] == ident), None)
        return KINDS[block["kind"]] if block else None
    if kind == "g":
        group = next((g for g in groups if g["id"] == ident), None)
        kinds = {b["id"]: b["kind"] for b in blocks}
        return group_limits(group, kinds, (repeats or {}).get(ident)) if group else None
    return None


def bundle_part() -> dict:
    """What the browser reads as ``bundle["tiles"]``."""
    return {
        "grid": {"cols": COLS, "rows": dict(ROWS), "review_rows": dict(REVIEW_ROWS)},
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
    stretches: bool = False,
) -> str | None:
    """Why ``layouts`` is not a usable arrangement of the screen (a plain sentence), or None. The
    blocks and groups are already checked."""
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
            )
            if found:
                return found
    return None


def _check_arrangement(
    tiles, page, device, where, by_id, grouped, blocks, groups, repeats, sizes, stretches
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
                or (FIXED[ident].get("line") and not stretches)
            ):
                return f"The {where} has a tile “{ref}” that does not belong on it."
        elif kind in by_id and ident in by_id[kind]:
            if kind == "b" and ident in grouped:
                return f"The block “{ident}” is in a group, so only its group is placed ({where})."
        else:
            return f"The {where} places “{ref}”, which does not exist."
        if t["x"] < 0 or t["y"] < 0 or t["w"] < 1 or t["h"] < 1:
            return f"The tile “{ref}” of the {where} is outside the grid."
        if t["x"] + t["w"] > COLS or t["y"] + t["h"] > rows_of(page, device):
            return f"The tile “{ref}” of the {where} is outside the grid."
        lim = limits(ref, blocks, groups, repeats)
        if not sizes:  # the shape only: what a tile may measure depends on the Run flow
            placed.append(t)
            continue
        if kind == "g" and lim["min"][0] <= t["w"] <= lim["max"][0] and t["h"] < lim["min"][1]:
            label = next(g.get("label") or ident for g in groups if g["id"] == ident)
            because = {
                "stretch": " because it repeats per stretch",
                "tile": " because it repeats per tile",
            }.get((repeats or {}).get(ident), "")
            return (
                f"The group “{label}” needs at least {lim['min'][1]} rows{because} "
                f"(on the {where})."
            )
        if (
            not lim["min"][0] <= t["w"] <= lim["max"][0]
            or not lim["min"][1] <= t["h"] <= lim["max"][1]
        ):
            return (
                f"The tile “{ref}” of the {where} is {t['w']} by {t['h']}; it can be "
                f"{lim['min'][0]} to {lim['max'][0]} columns wide and "
                f"{lim['min'][1]} to {lim['max'][1]} rows tall."
            )
        for other in placed:
            if overlap(t, other):
                return f"The tiles “{ref}” and “{other['ref']}” overlap on the {where}."
        placed.append(t)
    for ident in fixed_of(page, stretches):
        if f"f:{ident}" not in seen:
            return f"The {where} is missing the tile “{FIXED[ident]['name']}”, which cannot be removed."
    return None
