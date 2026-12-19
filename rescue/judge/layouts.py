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
