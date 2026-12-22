"""Does the Review page's list fit its tile for the maps of a stage (D134)?

The Review page has a scoring zone that aims at one device screen, and the signing section under
its fold. A list that needs more than its tile has makes the tile grow, so it is a Note, not an error.
What the list tile holds depends on the map: a Line map with more stretches asks "Lack of
progress" and "Checkpoint reached" once more per stretch, and a map with more elements has more rows
under "On the map". This module counts the rows the judge's list shows for a map and sets the height
they need (in columns, with the compact rows of ``rescue-judge.css`` § review zones) against the
height the tile has, as the designer's Checks.

The sizes are this module's: :func:`css_vars` hands them to the browser as CSS custom properties
(``bundle["tiles"]["css"]``), the renderer puts them on the judge root and ``rescue-judge.css`` reads them,
so the stylesheet repeats no number. ``tests/browser/test_rescue_judge_review_zone.py`` still measures the
drawn list against this count on the bundled templates.
"""

from __future__ import annotations

from rescue.judge import flows, tiles

#: The compact list: a row, a card's header (its Edit button, 40 px: a secondary control), a card's
#: padding and gap, the padding of the tile, and the narrowest a column of the list is (it lists in as many as fit).
ROW, HEAD, CARD_PAD, CARD_GAP, TILE_PAD, COL_MIN, COL_GAP = 32, 40, 16, 8, 16, 290, 16
#: A device's screen is this wide in the designer's frame and in Try it (the judge page is as wide as the window, D144),
#: its content is inset by ``SCREEN_PAD`` on each side, and the frame's bezel is ``FRAME_PAD``.
SCREEN_W = {"land": 1048, "port": 792, "phone": 414}
SCREEN_PAD, FRAME_PAD = 16, 12
#: The inner width of a device's screen: the width of its tile area.
SCREEN = {device: width - 2 * SCREEN_PAD for device, width in SCREEN_W.items()}
assert SCREEN == tiles.WIDTH
GRID_GAP, ROW_PX = tiles.GAP, tiles.ROW
#: What a frame holds besides the grid: the head (52 px), the screen's padding above and below and the gap under the head.
FRAME_CHROME = 90


def css_vars() -> dict[str, str]:
    """The sizes above as CSS custom properties, the one source of ``rescue-judge.css`` and ``renderer.js``."""
    sizes = {
        "row": ROW_PX,
        "gap": GRID_GAP,
        "list-row": ROW,
        "list-head": HEAD,
        "card-pad": CARD_PAD // 2,
        "card-gap": CARD_GAP,
        "tile-pad": TILE_PAD // 2,
        "col-min": COL_MIN,
        "col-gap": COL_GAP,
        "screen-side": SCREEN_PAD,
        "frame-pad": FRAME_PAD,
        "chrome": FRAME_CHROME,
        **{f"screen-{device}": width for device, width in SCREEN_W.items()},
    }
    return {f"--rj-{name}": f"{px}px" for name, px in sizes.items()}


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


def _over(layout, targets, facts_list, w, h):
    """The maps whose list needs more than a tile of ``w`` by ``h`` px has, worst first: ``(need, facts)``."""
    found = [(need_px(cards(layout, targets, f), w), f) for f in facts_list]
    return sorted(((need, f) for need, f in found if need > h), key=lambda x: -x[0])


def _stretches(n: int) -> str:
    return f"{n} stretch" + ("" if n == 1 else "es")


def _what(facts: dict, routes: bool) -> str:
    """The map a finding is about. ``routes``: the rules have stretches (a Line rule set), so a count of them means something."""
    if facts["name"]:
        return f"map “{facts['name']}”" + (
            f" ({_stretches(facts['stretches'])})" if routes and facts["stretches"] else ""
        )
    return f"the sample route ({_stretches(facts['stretches'])})" if routes else "the sample map"


def checks(layout: dict, targets, facts_list: list[dict]) -> list[dict]:
    """The Review page's one-screen findings for ``facts_list`` (a stage's maps: ``{"name",
    "stretches", "map_rows"}``; none: the sample): per tablet, a Note when the list tile is shorter
    than the worst map needs. One screen is a goal, not a rule: the tile grows and the page scrolls (D144)."""
    facts_list = facts_list or [SAMPLE]
    routes = bool(targets.rounds())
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
        over = _over(layout, targets, facts_list, tile["w"], tile["h"])
        if not over:
            continue
        need, worst = over[0]
        more = f" and {len(over) - 1} more" if len(over) > 1 else ""
        what = _what(worst, routes)
        found.append(
            {
                "level": "note",
                "text": (
                    f"{what[0].upper()}{what[1:]}{more} has more than fits one screen on the Review page, "
                    f"{tiles.DEVICE_NAMES[device]}: the list needs about {need} px and its tile has {tile['h']} px, "
                    "so the tile grows and the page scrolls. Make the tile taller or wider to keep the scoring on one screen."
                ),
                "sel": f"tile:f:rv_list@{device}",
            }
        )
    return found
