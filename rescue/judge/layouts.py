"""The arrangement a judge screen starts with, and the repairs a screen gets when it is read.

The default: the fixed tiles where the judge expects them and every group and block not in a group in the
first free place, for each page and device. It is used when an old (version 1) screen is upgraded and for
a new, empty template. Whatever the screen holds, the result has no overlap and nothing outside the
screen: a tile that finds no room is left out of that device's arrangement (the designer's Checks then say
the block is not on every device).

Version 3 screens place tiles on a grid of 12 columns and 56 px rows; :func:`cells_to_px` reads such an
arrangement into the pixels of version 4 (the same visual places). The defaults below are laid out on that
grid, in cells, and converted.
"""

from __future__ import annotations

from rescue.judge import tiles

#: Where the fixed tiles of each page go, per device, in cells: (fixed id, x, y, w, h). The first rows of
#: the free space start under them.
ANCHORS = {
    "start": {
        "land": [
            ("st_name", 0, 0, 4, 4),
            ("st_inspection", 4, 0, 4, 4),
            ("st_team_photo", 0, 4, 4, 4),
            ("st_robot_photo", 4, 4, 4, 4),
            ("st_clock", 8, 0, 4, 3),
            ("st_actions", 8, 3, 4, 3),
        ],
        "port": [
            ("st_clock", 0, 0, 6, 3),
            ("st_actions", 6, 0, 6, 3),
            ("st_name", 0, 3, 6, 4),
            ("st_inspection", 6, 3, 6, 4),
            ("st_team_photo", 0, 7, 6, 4),
            ("st_robot_photo", 6, 7, 6, 4),
        ],
        "phone": [
            ("st_clock", 0, 0, 12, 3),
            ("st_actions", 0, 3, 12, 3),
            ("st_name", 0, 6, 12, 4),
            ("st_inspection", 0, 10, 12, 3),
            ("st_team_photo", 0, 13, 12, 4),
            ("st_robot_photo", 0, 17, 12, 4),
        ],
    },
    "scoring": {
        "land": [("sc_clock", 8, 0, 4, 2), ("sc_map", 0, 0, 8, 7), ("sc_runctl", 0, 7, 8, 2)],
        "port": [("sc_clock", 0, 0, 6, 2), ("sc_runctl", 6, 0, 6, 2), ("sc_map", 0, 2, 12, 7)],
        "phone": [("sc_clock", 0, 0, 12, 2), ("sc_map", 0, 2, 12, 6), ("sc_runctl", 0, 8, 12, 3)],
    },
    "review": {
        "land": [("rv_list", 0, 0, 8, 9), ("rv_score", 8, 0, 4, 9)],
        "port": [("rv_score", 0, 0, 12, 4), ("rv_list", 0, 4, 12, 10)],
        "phone": [("rv_score", 0, 0, 12, 6), ("rv_list", 0, 6, 12, 10)],
    },
}
#: The rows of the version 3 grid.
_ROWS = {"land": 12, "port": 18, "phone": 28}
_REVIEW_ROWS = {"land": 9, "port": 14, "phone": 28}
#: How wide a block or group tile starts per device, in cells (None: its default width).
WIDTH = {"land": None, "port": 6, "phone": 12}

STRIP = "f:sc_stretches"
CLOCK = "f:sc_clock"
GAP = tiles.GAP


def _rows(page: str, device: str) -> int:
    return (_REVIEW_ROWS if page == "review" else _ROWS)[device]


def _first_fit(placed: list[dict], w: int, h: int, rows: int) -> dict | None:
    for y in range(rows - h + 1):
        for x in range(tiles.COLS - w + 1):
            spot = {"x": x, "y": y, "w": w, "h": h}
            if not any(tiles.overlap(spot, t) for t in placed):
                return spot
    return None


def default_cells(doc: dict, pages: dict[str, list[str]] | None = None) -> dict:
    """The arrangements of ``doc`` (a screen's ``blocks`` and ``groups``, and ``repeats``: group id -> how
    often the Run flow draws it, which sets a group tile's height) on the version 3 grid, in cells: the
    fixed tiles, then the refs in ``pages`` (``{page: [ref, ...]}``, placed in order) on their page. By
    default every group and every block outside a group goes on the Scoring page, the groups first."""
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
            rows = _rows(page, device)
            placed = [
                {"ref": f"f:{ident}", "x": x, "y": y, "w": w, "h": h}
                for ident, x, y, w, h in ANCHORS[page][device]
            ]
            for ref in pages.get(page, []):
                lim = tiles.limits_cells(ref, blocks, groups, doc.get("repeats"))
                width = WIDTH[device] or lim["def"][0]
                width = min(max(width, lim["min"][0]), lim["max"][0])
                spot = _first_fit(placed, width, lim["def"][1], rows) or _first_fit(
                    placed, *lim["min"], rows
                )
                if spot:
                    placed.append({"ref": ref, **spot})
            out[page][device] = placed
    return out


def default_layouts(doc: dict, pages: dict[str, list[str]] | None = None) -> dict:
    """:func:`default_cells` in px (a version 4 arrangement)."""
    return cells_to_px(default_cells(doc, pages))


#: The tile that held the whole team check before it was split.
OLD_CHECKS = "f:st_checks"


def _well_formed(layouts) -> bool:
    """Whether ``layouts`` is pages of devices of lists of tiles with whole-number sizes (the check says why not)."""
    return isinstance(layouts, dict) and all(
        isinstance(devices, dict)
        and all(
            isinstance(arr, list)
            and all(
                isinstance(t, dict) and all(type(t.get(k)) is int for k in ("x", "y", "w", "h"))
                for t in arr
            )
            for arr in devices.values()
        )
        for devices in layouts.values()
    )


def cells_to_px(layouts, blocks: list[dict] | None = None, groups: list[dict] | None = None):
    """A version 3 ``layouts`` (cells) read into version 4 px: each tile where its cells lie on its device. A tile
    that ends up narrower than its least width (a phone's or portrait's narrow column) is widened to it and
    pushes the tiles it then overlaps down; one that leaves the screen goes from that arrangement, or, for a
    locked tile, the device gets the default arrangement. Not changed when it is malformed (the check says why)."""
    if not _well_formed(layouts) or not all(
        page in tiles.PAGES and device in tiles.DEVICES
        for page, devices in layouts.items()
        for device in devices
    ):
        return layouts
    out = {}
    for page, devices in layouts.items():
        out[page] = {}
        for device, arr in devices.items():
            moved = [
                {"ref": t.get("ref"), **tiles.cell_rect(device, t["x"], t["y"], t["w"], t["h"])}
                for t in arr
            ]
            for t in moved:
                lim = (
                    tiles.limits(t["ref"], blocks or [], groups or [])
                    if blocks is not None
                    else None
                )
                if t["ref"] == OLD_CHECKS:  # its least width, before the split into four
                    t["w"] = min(max(t["w"], tiles.wpx(4)), tiles.WIDTH[device] - t["x"])
                if lim and t["w"] < lim["min"][0]:
                    t["w"] = min(lim["min"][0], tiles.WIDTH[device] - t["x"])
            out[page][device] = _settle(moved, page, device)
    return out


def _settle(arr: list[dict], page: str, device: str) -> list[dict]:
    """``arr`` with tiles that overlap an earlier one (reading order) pushed below it; a tile that then leaves
    the screen is dropped, a locked one gives the device its default arrangement."""
    height = tiles.height_of(page, device)
    out: list[dict] = []
    for t in sorted(arr, key=lambda t: (t["y"], t["x"])):
        while hit := [o for o in out if tiles.overlap(t, o)]:
            t["y"] = max(o["y"] + o["h"] + GAP for o in hit)
        if t["y"] + t["h"] > height or t["x"] + t["w"] > tiles.WIDTH[device]:
            if str(t["ref"]).startswith("f:"):
                return _default_px(page, device)
            continue
        out.append(t)
    return out


#: What the Run clock's content measures in the browser (the clock and its play button, ``Renderer.measureGroup``; exact),
#: the height of the clock in a default arrangement, the least the designer lets a clock be.
CLOCK_HEIGHT = 78


def _default_px(page: str, device: str) -> list[dict]:
    out = [
        {"ref": f"f:{ident}", **tiles.cell_rect(device, x, y, w, h)}
        for ident, x, y, w, h in ANCHORS[page][device]
    ]
    for t in out:
        if t["ref"] == CLOCK:
            t["h"] = CLOCK_HEIGHT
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
        if not isinstance(arrangement, list) or device not in tiles.REVIEW_HEIGHT:
            return layouts  # malformed: the check says so
        kept = [t for t in arrangement if not (isinstance(t, dict) and t.get("ref") == "f:rv_sign")]
        had_sign = len(kept) != len(arrangement)
        low = any(
            isinstance(t, dict)
            and isinstance(t.get("y"), int)
            and isinstance(t.get("h"), int)
            and t["y"] + t["h"] > tiles.REVIEW_HEIGHT[device]
            for t in kept
        )
        if (
            low or had_sign
        ):  # the defaults fill the zone, so a block tile placed here before goes too
            kept = _default_px("review", device)
        fixed[device] = kept
    return {**layouts, "review": fixed}


def _split(r: dict) -> list[dict]:
    """The four team check tiles inside the rectangle ``r`` of the old one: name and inspection over the two
    photos where it is wide enough for two, else one under the other."""
    x, y, w, h = (r[k] for k in ("x", "y", "w", "h"))
    gap, snap = GAP, tiles.SNAP
    if w >= 504:
        left, top = (w - gap) // 2 // snap * snap, max(56, h * 35 // 100 // snap * snap)
        right, low = w - left - gap, h - top - gap
        rects = [
            ("st_name", x, y, left, top),
            ("st_inspection", x + left + gap, y, right, top),
            ("st_team_photo", x, y + top + gap, left, low),
            ("st_robot_photo", x + left + gap, y + top + gap, right, low),
        ]
    else:
        each = (h - 3 * gap) // 4
        ids = ("st_name", "st_inspection", "st_team_photo", "st_robot_photo")
        rects = [(ident, x, y + i * (each + gap), w, each) for i, ident in enumerate(ids)]
    return [{"ref": f"f:{i}", "x": a, "y": b, "w": c, "h": d} for i, a, b, c, d in rects]


def removed_checks(layouts: dict) -> set[str]:
    """The start checks (``team``, ``robot``) whose photo tile the screen no longer has: nobody is asked."""
    refs = {t["ref"] for arr in layouts.get("start", {}).values() for t in arr}
    if OLD_CHECKS in refs:
        return set()
    return {key for key in ("team", "robot") if f"f:st_{key}_photo" not in refs}


def split_checks(layouts: dict) -> dict:
    """``layouts`` with the old combined check tile of the Start page replaced, on every device, by the four
    tiles inside its rectangle. Works on a copy; anything else (also a malformed one) is left as it is."""
    start = layouts.get("start")
    if not isinstance(start, dict) or not _well_formed({"start": start}):
        return layouts
    fixed = {
        device: [n for t in arr for n in (_split(t) if t.get("ref") == OLD_CHECKS else [t])]
        for device, arr in start.items()
    }
    return {**layouts, "start": fixed}


def repair_stretches(layouts: dict, stretches: bool) -> dict:
    """``layouts`` with the Stretches tile where a Line screen has it (``stretches``: the league type is Line) and nowhere else:
    on the Scoring page of every device. A missing one is added, right below the clock (an 8 px gap, at its left edge, the
    clock's width) when that is free, else in the first free spot; one that exists is never moved or resized (the clock and
    the tile are placed independently, D144). A device with no free room for it is left as it is. Works on a copy;
    idempotent."""
    scoring = layouts.get("scoring")
    if not isinstance(scoring, dict):
        return layouts
    fixed = {}
    for device, arrangement in scoring.items():
        if not isinstance(arrangement, list) or device not in tiles.HEIGHT:
            return layouts  # malformed: the check says so
        if not all(
            isinstance(t, dict) and all(type(t.get(k)) is int for k in ("x", "y", "w", "h"))
            for t in arrangement
        ):
            return layouts  # malformed: the check says so
        kept = [dict(t) for t in arrangement if t.get("ref") != STRIP]
        old = next((t for t in arrangement if t.get("ref") == STRIP), None)
        if not stretches:
            fixed[device] = kept
        elif old is not None:
            fixed[device] = [*kept, dict(old)]
        else:
            fixed[device] = _with_strip(kept, device)
    return {**layouts, "scoring": fixed}


def _first_fit_px(placed: list[dict], w: int, h: int, width: int, height: int) -> dict | None:
    for y in range(0, height - h + 1, tiles.SNAP):
        for x in range(0, width - w + 1, tiles.SNAP):
            spot = {"x": x, "y": y, "w": w, "h": h}
            if not any(tiles.overlap(spot, t) for t in placed):
                return spot
    return None


def _strip_size(clock: dict | None) -> tuple[int, int]:
    lim = tiles.FIXED["sc_stretches"]
    width = clock["w"] if clock else lim["def"][0]
    return min(max(width, lim["min"][0]), lim["max"][0]), lim["def"][1]


def _with_strip(kept: list[dict], device: str) -> list[dict]:
    """``kept`` (a Line Scoring arrangement without the Stretches tile) with the tile added; unchanged when nothing is
    free (the check then says the tile is missing)."""
    screen_w, screen_h = tiles.WIDTH[device], tiles.HEIGHT[device]
    clock = next((t for t in kept if t.get("ref") == CLOCK), None)
    w, h = _strip_size(clock)
    spots = []
    if clock:
        spots.append({"x": clock["x"], "y": clock["y"] + clock["h"] + GAP, "w": w, "h": h})
    if (fit := _first_fit_px(kept, w, h, screen_w, screen_h)) is not None:
        spots.append(fit)
    for spot in spots:
        inside = spot["x"] + spot["w"] <= screen_w and spot["y"] + spot["h"] <= screen_h
        if inside and not any(tiles.overlap(spot, t) for t in kept):
            return [*kept, {"ref": STRIP, **spot}]
    return kept
