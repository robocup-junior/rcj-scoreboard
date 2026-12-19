"""Does the Review page's list fit its tile for the maps of a stage (D134)?

The Review page has a scoring zone, one device screen with no scrolling, and the signing section under
its fold. What the list tile holds depends on the map: a Line map with more stretches asks "Lack of
progress" and "Checkpoint reached" once more per stretch, and a map with more elements has more rows
under "On the map". This module counts the rows the judge's list shows for a map and sets the height
they need (in columns, with the compact rows of ``rescue-judge.css`` § review zones) against the
height the tile has, as the designer's Checks.

The pixel constants repeat the stylesheet's; ``tests/browser/test_rescue_judge_review_zone.py`` holds
the two together on the bundled templates.
"""

from __future__ import annotations

from rescue.judge import flows, tiles

#: The compact list: a row, a card's header (its Edit button, 40 px: a secondary control), a card's
#: padding and gap, the padding of the tile, and the narrowest a column of the list is (it lists in as many as fit).
ROW, HEAD, CARD_PAD, CARD_GAP, TILE_PAD, COL_MIN, COL_GAP = 32, 40, 16, 8, 16, 290, 16
#: The inner width of a device's screen (the designer's frame), for the width a tile has.
SCREEN = {"land": 1048 - 32, "port": 792 - 32, "phone": 414 - 32}
GRID_GAP, ROW_PX = 8, 56
#: What a template is judged on when the stage has no map: a Line route of 4 stretches and 10 map rows.
SAMPLE = {"name": None, "stretches": 4, "map_rows": 10}
#: The tablets; a phone may scroll (D134).
DEVICES = ("land", "port")


def _round_block(block: dict, targets) -> bool:
    link = block.get("link") or {}
    if link.get("field") and link.get("input") in targets.rounds():
        return True
    return (targets.controls.get(link.get("control")) or {}).get("per") == "round"


def cards(layout: dict, targets, facts: dict) -> list[int]:
    """The row count of each card of the judge's Review list for a map: On the map, one card per
    group or block the Scoring page places (the Review lists what the judge was asked), and Time."""
    blocks = {b["id"]: b for b in layout["blocks"]}
    groups = {g["id"]: g for g in layout["groups"]}
    repeats = flows.repeats(layout)
    stretches = facts["stretches"] or 1
    placed = {t["ref"] for arr in (layout["layouts"].get("scoring") or {}).values() for t in arr}
    out = [facts["map_rows"]] if facts["map_rows"] else []
    for ref in sorted(placed):
        kind, _, ident = ref.partition(":")
        if kind == "g" and ident in groups:
            if repeats.get(ident) in (None, "tile"):
                continue  # never asked, or on the map tile's list
            members = [blocks[m] for m in groups[ident]["members"] if m in blocks]
        elif kind == "b" and ident in blocks:
            members = [blocks[ident]]
        else:
            continue
        rows = sum(
            stretches if _round_block(m, targets) else 1
            for m in members
            if m["kind"] not in ("text", "button")
        )
        if rows:
            out.append(rows)
    return [*out, 1]


def need_px(rows: list[int], width: int) -> int:
    """The height the cards take in the columns a list ``width`` px wide holds (balanced columns)."""
    columns = max(1, (width - TILE_PAD + COL_GAP) // (COL_MIN + COL_GAP))
    # a card of one row is one line: its title, value and Edit button
    total = sum(CARD_PAD + HEAD + (n * ROW if n > 1 else 0) + CARD_GAP for n in rows)
    return -(-total // columns) + (ROW if columns > 1 else 0) + TILE_PAD


def tile_px(device: str, w: int, h: int) -> tuple[int, int]:
    col = (SCREEN[device] - 11 * GRID_GAP) / 12
    return round(w * col + (w - 1) * GRID_GAP), h * ROW_PX + (h - 1) * GRID_GAP


def _worst(layout, targets, facts_list, device, w, h):
    width, height = tile_px(device, w, h)
    found = [(need_px(cards(layout, targets, f), width), f) for f in facts_list]
    over = [(need, f) for need, f in found if need > height]
    return height, sorted(over, key=lambda x: -x[0])


def _shapes(device: str):
    """The sizes the list tile can take beside the score tile at its least size: ``(w, h)``."""
    rows = tiles.rows_of("review", device)
    least_w, least_h = tiles.FIXED["rv_score"]["min"]
    lst = tiles.FIXED["rv_list"]
    for w in range(lst["min"][0], tiles.COLS + 1):
        h = min(rows if w <= tiles.COLS - least_w else rows - least_h, lst["max"][1])
        if h >= lst["min"][1]:
            yield w, h


def _what(facts: dict) -> str:
    stretches = f" ({facts['stretches']} stretches)" if facts["stretches"] else ""
    return (
        f"map “{facts['name']}”{stretches}" if facts["name"] else "the sample route (4 stretches)"
    )


def checks(layout: dict, targets, facts_list: list[dict]) -> list[dict]:
    """The Review page's one-screen findings for ``facts_list`` (a stage's maps: ``{"name",
    "stretches", "map_rows"}``; none: the sample): per tablet, a Must fix when the list tile is too
    short for the worst map though a bigger tile would hold it, a Note when no tile on the page could
    (the list then scrolls inside its tile, D134)."""
    facts_list = facts_list or [SAMPLE]
    found = []
    for device in DEVICES:
        tile = next(
            (
                t
                for t in (layout["layouts"].get("review") or {}).get(device, [])
                if t["ref"] == "f:rv_list"
            ),
            None,
        )
        if tile is None:
            continue
        height, over = _worst(layout, targets, facts_list, device, tile["w"], tile["h"])
        if not over:
            continue
        # a map some legal shape of the list holds (the score tile keeps its least size) is a Must fix: a
        # bigger tile would fix it; one no shape holds is a Note: the list scrolls inside its tile
        holds = [
            (need, f)
            for need, f in over
            if any(not _worst(layout, targets, [f], device, w, h)[1] for w, h in _shapes(device))
        ]
        where = tiles.DEVICE_NAMES[device]
        if holds:
            need, worst = holds[0]
            more = f" and {len(holds) - 1} more" if len(holds) > 1 else ""
            found.append(
                {
                    "level": "must",
                    "text": (
                        f"Too tall for {_what(worst)}{more}: on the Review page, {where}, the list needs about "
                        f"{need} px and its tile has {height} px. Make the tile taller or wider so the "
                        "scoring fits one screen."
                    ),
                    "sel": f"tile:f:rv_list@{device}",
                }
            )
        scrolls = [f for _, f in over if (_, f) not in holds]
        if scrolls:
            worst = scrolls[0]
            more = f" and {len(scrolls) - 1} more" if len(scrolls) > 1 else ""
            what = _what(worst)
            found.append(
                {
                    "level": "note",
                    "text": (
                        f"{what[0].upper()}{what[1:]}{more} has more than the Review list can hold on one "
                        f"screen ({where}): the list scrolls inside its tile."
                    ),
                    "sel": f"tile:f:rv_list@{device}",
                }
            )
    return found
