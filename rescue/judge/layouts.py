"""The arrangement a judge screen starts with: the fixed tiles where the judge expects them and
every group and block not in a group in the first free cells, for each page and device.

It is used when an old (version 1) screen is upgraded and for a new, empty template. Whatever the
screen holds, the result has no overlap and nothing outside the grid: a tile that finds no room is
left out of that device's arrangement (the designer's Checks then say the block is not on every
device).
"""

from __future__ import annotations

from rescue.judge import tiles

#: Where the fixed tiles of each page go, per device: (fixed id, x, y, w, h). The first rows of the
#: free space start under them.
ANCHORS = {
    "start": {
        "land": [("st_clock", 8, 0, 4, 3), ("st_checks", 0, 0, 8, 8), ("st_actions", 8, 3, 4, 3)],
        "port": [("st_clock", 0, 0, 6, 3), ("st_actions", 6, 0, 6, 3), ("st_checks", 0, 3, 12, 8)],
        "phone": [
            ("st_clock", 0, 0, 12, 3),
            ("st_actions", 0, 3, 12, 3),
            ("st_checks", 0, 6, 12, 10),
        ],
    },
    "scoring": {
        "land": [("sc_clock", 8, 0, 4, 2), ("sc_map", 0, 0, 8, 7), ("sc_runctl", 0, 7, 8, 2)],
        "port": [("sc_clock", 0, 0, 6, 2), ("sc_runctl", 6, 0, 6, 2), ("sc_map", 0, 2, 12, 7)],
        "phone": [("sc_clock", 0, 0, 12, 2), ("sc_map", 0, 2, 12, 6), ("sc_runctl", 0, 8, 12, 3)],
    },
    "review": {
        "land": [("rv_list", 0, 0, 8, 8), ("rv_score", 8, 0, 4, 8)],
        "port": [("rv_score", 0, 0, 12, 4), ("rv_list", 0, 4, 12, 10)],
        "phone": [("rv_score", 0, 0, 12, 6), ("rv_list", 0, 6, 12, 10)],
    },
}
#: How wide a block or group tile starts per device (None: its default width).
WIDTH = {"land": None, "port": 6, "phone": 12}


def _first_fit(placed: list[dict], w: int, h: int, rows: int) -> dict | None:
    for y in range(rows - h + 1):
        for x in range(tiles.COLS - w + 1):
            spot = {"x": x, "y": y, "w": w, "h": h}
            if not any(tiles.overlap(spot, t) for t in placed):
                return spot
    return None


def default_layouts(doc: dict, pages: dict[str, list[str]] | None = None) -> dict:
    """The arrangements of ``doc`` (a screen's ``blocks`` and ``groups``, and ``repeats``: group id ->
    how often the Run flow draws it, which sets a group tile's height): the fixed tiles, then the
    refs in ``pages`` (``{page: [ref, ...]}``, placed in order) on their page. By default every
    group and every block outside a group goes on the Scoring page, the groups first."""
    blocks, groups = doc.get("blocks", []), doc.get("groups", [])
    if pages is None:
        grouped = {m for g in groups for m in g["members"]}
        pages = {
            "scoring": [f"g:{g['id']}" for g in groups]
            + [f"b:{b['id']}" for b in blocks if b["id"] not in grouped]
        }
    out: dict = {}
    for page in tiles.PAGES:
        out[page] = {}
        for device in tiles.DEVICES:
            rows = tiles.rows_of(page, device)
            placed = [
                {"ref": f"f:{ident}", "x": x, "y": y, "w": w, "h": h}
                for ident, x, y, w, h in ANCHORS[page][device]
            ]
            for ref in pages.get(page, []):
                lim = tiles.limits(ref, blocks, groups, doc.get("repeats"))
                width = WIDTH[device] or lim["def"][0]
                width = min(max(width, lim["min"][0]), lim["max"][0])
                spot = _first_fit(placed, width, lim["def"][1], rows) or _first_fit(
                    placed, *lim["min"], rows
                )
                if spot:
                    placed.append({"ref": ref, **spot})
            out[page][device] = placed
    return out


def repair_review(layouts: dict) -> dict:
    """``layouts`` with the Review page made to fit one screen (D134): the signing tile that used to be
    placed is dropped, and a device arrangement that reached below the zone or placed it is replaced by
    the default (what an organizer arranged before the zone existed was made for a taller page). Works on a copy; other pages stay."""
    review = layouts.get("review")
    if not isinstance(review, dict):
        return layouts
    fixed = {}
    for device, arrangement in review.items():
        if not isinstance(arrangement, list) or device not in tiles.REVIEW_ROWS:
            return layouts  # malformed: the check says so
        kept = [t for t in arrangement if not (isinstance(t, dict) and t.get("ref") == "f:rv_sign")]
        had_sign = len(kept) != len(arrangement)
        low = any(
            isinstance(t, dict)
            and isinstance(t.get("y"), int)
            and isinstance(t.get("h"), int)
            and t["y"] + t["h"] > tiles.REVIEW_ROWS[device]
            for t in kept
        )
        if (
            low or had_sign
        ):  # the defaults fill the zone, so a block tile placed here before goes too
            kept = [
                {"ref": f"f:{ident}", "x": x, "y": y, "w": w, "h": h}
                for ident, x, y, w, h in ANCHORS["review"][device]
            ]
        fixed[device] = kept
    return {**layouts, "review": fixed}


STRIP = "f:sc_stretches"
CLOCK = "f:sc_clock"


def repair_stretches(layouts: dict, stretches: bool) -> dict:
    """``layouts`` with the Stretches tile where a Line screen has it (``stretches``: the league type is Line) and nowhere else: on the
    Scoring page of every device, directly below the clock and as wide as the clock, keeping its height
    (2 rows at first). A tile in its cells moves down, in reading order, as far as it must; one that
    then leaves the grid goes from that arrangement (the Checks say it is not on every device). When a locked tile would
    leave the grid, the device gets the default arrangement. Works on a copy; idempotent."""
    scoring = layouts.get("scoring")
    if not isinstance(scoring, dict):
        return layouts
    fixed = {}
    for device, arrangement in scoring.items():
        if not isinstance(arrangement, list) or device not in tiles.ROWS:
            return layouts  # malformed: the check says so
        if not all(
            isinstance(t, dict) and all(type(t.get(k)) is int for k in ("x", "y", "w", "h"))
            for t in arrangement
        ):
            return layouts  # malformed: the check says so
        kept = [dict(t) for t in arrangement if t.get("ref") != STRIP]
        old = next((t for t in arrangement if t.get("ref") == STRIP), None)
        clock = next((t for t in kept if t.get("ref") == CLOCK), None)
        if not stretches or clock is None:
            fixed[device] = kept
            continue
        height = old["h"] if old else tiles.FIXED["sc_stretches"]["def"][1]
        fixed[device] = _pin(kept, clock, height, tiles.ROWS[device], device)
    return {**layouts, "scoring": fixed}


def _pin(kept: list[dict], clock: dict, height: int, rows: int, device: str) -> list[dict]:
    lim = tiles.FIXED["sc_stretches"]
    strip = {
        "ref": STRIP,
        "x": clock["x"],
        "y": clock["y"] + clock["h"],
        "w": min(max(clock["w"], lim["min"][0]), lim["max"][0]),
        "h": min(max(height, lim["min"][1]), lim["max"][1]),
    }
    # moved: the strip and every tile it pushed; placed: the tiles that stay where they are
    placed, moved = [clock], [strip]
    out = [clock, strip]
    todo = sorted((t for t in kept if t is not clock), key=lambda t: (t["y"], t["x"]))
    for i, t in enumerate(todo):
        if any(tiles.overlap(t, o) for o in moved):
            while hit := [o for o in (*moved, *placed) if tiles.overlap(t, o)]:
                t["y"] = max(o["y"] + o["h"] for o in hit)
            if t["y"] + t["h"] > rows:
                if t["ref"].startswith("f:"):
                    return _default(device, strip["h"])
                room = _first_fit([*out, *todo[i + 1 :]], t["w"], t["h"], rows)  # free cells
                if room is None:
                    continue
                t.update(room)
            moved.append(t)
        else:
            placed.append(t)
        out.append(t)
    return out


def _default(device: str, height: int) -> list[dict]:
    base = [
        {"ref": f"f:{ident}", "x": x, "y": y, "w": w, "h": h}
        for ident, x, y, w, h in ANCHORS["scoring"][device]
    ]
    clock = next(t for t in base if t["ref"] == CLOCK)
    return _pin(base, clock, height, tiles.ROWS[device], device)
