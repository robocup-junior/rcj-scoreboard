"""Does the Review page's list fit its tile for the maps of a stage (D134)?

The Review page has a scoring zone, one device screen with no scrolling, and the signing section under
its fold. What the list tile holds depends on the map: a Line map with more stretches asks "Lack of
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
#: A device's screen is this wide (the frame of the designer and Try it, and the width the judge page is drawn for),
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


def _worst(layout, targets, facts_list, device, w, h):
    """The maps whose list needs more than a tile of ``w`` by ``h`` px has, worst first, and the height."""
    found = [(need_px(cards(layout, targets, f), w), f) for f in facts_list]
    over = [(need, f) for need, f in found if need > h]
    return h, sorted(over, key=lambda x: -x[0])


def _shapes(device: str):
    """The sizes the list tile can take beside the score tile at its least size: ``(w, h)`` in px."""
    height, width = tiles.REVIEW_HEIGHT[device], tiles.WIDTH[device]
    least_w, least_h = tiles.FIXED["rv_score"]["min"]
    lst = tiles.FIXED["rv_list"]
    for w in range(lst["min"][0], width + 1, tiles.SNAP):
        h = min(
            height if w <= width - least_w - tiles.GAP else height - least_h - tiles.GAP,
            lst["max"][1],
        )
        if h >= lst["min"][1]:
            yield w, h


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
    "stretches", "map_rows"}``; none: the sample): per tablet, a Must fix when the list tile is too
    short for the worst map though a bigger tile would hold it, a Note when no tile on the page could
    (the list then scrolls inside its tile, D134)."""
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
                        f"Too tall for {_what(worst, routes)}{more}: on the Review page, {where}, the list needs about "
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
            what = _what(worst, routes)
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


#: The smallest tablets the judge page supports (viewport width, height in px): the page scales the device's
#: reference frame to fit them, uniformly (D143). What the page keeps outside the scaled frame, in px: above it
#: the top bar and padding, below it padding (the Review page also keeps its unscaled Next row). Inside the
#: frame: ``FRAME_CHROME`` (padding and head, 90) and, on the Scoring page, a 52 px slot for the banners.
VIEWPORTS = {"land": (1024, 768), "port": (768, 1024)}
PAGE_ABOVE, PAGE_BELOW, NEXT_ROW, BANNER_SLOT = 56, 16, 60, 52
#: A control is 44 px in the frame; below ``LEAST_TARGET`` px on screen it is a Must fix.
TARGET, LEAST_TARGET = 44, 36


def scale_at(device: str, bottom: int, page: str = "scoring") -> float:
    """The scale the judge page gives a frame whose tile area ends ``bottom`` px down, on the smallest tablet of
    ``device`` (what ``fitJudge`` in ``renderer.js`` computes)."""
    width, height = VIEWPORTS[device]
    room = height - PAGE_ABOVE - PAGE_BELOW - (NEXT_ROW if page == "review" else 0)
    frame = FRAME_CHROME + bottom + (BANNER_SLOT if page == "scoring" else 0)
    return min(width / SCREEN_W[device], room / frame)


def safe_height(device: str) -> int:
    """How far down a Scoring tile area can reach before the smallest tablet shows a 44 px control under 36 px
    (what the designer puts new tiles within); the whole area for a phone, which scrolls."""
    if device not in VIEWPORTS:
        return tiles.HEIGHT[device]
    room = VIEWPORTS[device][1] - PAGE_ABOVE - PAGE_BELOW
    bottom = int(room * TARGET / LEAST_TARGET) - FRAME_CHROME - BANNER_SLOT
    return min(tiles.HEIGHT[device], bottom // tiles.SNAP * tiles.SNAP)


def scale_checks(layout: dict) -> list[dict]:
    """A Must fix for each page and tablet where the lowest tile reaches so far down that the frame, scaled to the
    smallest supported tablet, would show a 44 px control smaller than 36 px."""
    found = []
    for page in tiles.PAGES:
        for device in VIEWPORTS:
            arrangement = ((layout["layouts"].get(page) or {}).get(device)) or []
            if not arrangement:
                continue
            lowest = max(arrangement, key=lambda t: t["y"] + t["h"])
            bottom = tiles.REVIEW_HEIGHT[device] if page == "review" else lowest["y"] + lowest["h"]
            scale = scale_at(device, bottom, page)
            if TARGET * scale >= LEAST_TARGET:
                continue
            width, height = VIEWPORTS[device]
            found.append(
                {
                    "level": "must",
                    "text": (
                        f"Too tall for a {width} by {height} px tablet: on the {tiles.PAGE_NAMES[page]} page, "
                        f"{tiles.DEVICE_NAMES[device]}, the screen is shown at {round(scale * 100)}% there, "
                        f"so a 44 px button is {round(TARGET * scale)} px. Move the lowest tile up or "
                        f"make the page shorter (the bottom is at {bottom} px)."
                    ),
                    "sel": f"tile:{lowest['ref']}@{device}",
                }
            )
    return found
