#!/usr/bin/env python3
"""One-off (D78): turn the shipped Line tile pictures into drawings.

    uv run --with pillow --with numpy --with scipy --with scikit-image \\
        python scripts/convert_tile_pictures.py [--only tile-3,tile-4] [--write]

For each tile of ``rescue/maps/tile_library/rcj-line-tiles.json`` the script reads the picture, traces
the black lines to centre lines (skeleton, pruned, joined through junctions), fits straight segments
and circle arcs to them (a tolerance of a millimetre or so), finds the green markers and the red
areas, draws the shapes again and compares with the picture. A conversion is **accepted** only when

* the black pixels of the drawing and of the picture overlap with IoU >= 0.9,
* the drawing's edge points (``connections.design_edges``) are exactly the middles of the sides the
  committee's ``paths`` name,
* the drawing's routes (``connections.design_paths``) are the committee's ``paths``, and
* the drawing has no problem (``connections.check_design``).

Otherwise the tile stays a picture and the report says why. ``--write`` rewrites the JSON (accepted
tiles get ``shapes``, ``role`` and the measured ``iou``; the picture name and ``paths`` stay as the
reference) and ``docs/superpowers/tile-picture-conversion.md`` (the report). Without it the script only
prints the report. Kept in the repo as the record of how the shapes were made; it is not run by the app.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from skimage.measure import approximate_polygon, find_contours
from skimage.morphology import skeletonize

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rescue.maps.tile_library import connections, drawing, markers  # noqa: E402

BUNDLED = ROOT / "rescue/maps/tile_library/rcj-line-tiles.json"
PICTURES = ROOT / "static/images/rescue/line/tiles"
REPORT = ROOT / "docs/superpowers/tile-picture-conversion.md"
SIZE = drawing.SIZE_MM
IOU_MIN = 0.9
GOOD_IOU = 0.935  # a fit this close is good enough; among those the fewest shapes wins
TOLERANCES = (1.8, 1.4, 1.0, 0.7, 0.5)
EDGE_SNAP_MM = 10  # a line that meets a side within this of its middle is moved onto the middle
SIDE_OF = {"left": "west", "top": "north", "right": "east", "bottom": "south"}
#: Pictures that stay pictures whatever the trace says, by the tile's stable id, and why.
KEEP = {
    "rcj-line-049": "the picture draws the line as a hollow outline: no solid line has its pixels",
}
#: Tiles where the committee's ``paths`` disagree with the picture, by id. The organizer's decision:
#: the picture wins. The drawing's edge points and routes come from the picture; only the drawing's
#: own checks (``check_design``) and the overlap with the picture are required.
PICTURE_WINS = {
    "rcj-line-039": "the picture is a T with a stem to the top; the paths listed only left and right",
    "rcj-line-046": "the picture is a T whose line starts inside the tile and reaches only the bottom edge",
    "rcj-line-083": "the finish tile has one connection (the bottom edge): an end-role drawing",
}
#: What makes a tile of a role look different from a normal tile (``connections.check_design``) when
#: its picture shows nothing of the kind: a filled green square where its line begins. Added to the
#: drawing of a start tile, whose picture is a plain T.
ROLE_MARKS = {
    "start": [
        {
            "kind": "area",
            "colour": drawing.MARKER_GREEN,
            "width": 0,
            "points": [[135, 135], [165, 135], [165, 165], [135, 165]],
        }
    ],
}


# --- the picture --------------------------------------------------------------------------------


def load(name: str):
    """The picture as a 300 x 300 RGB array (one pixel a millimetre), composited on white."""
    im = Image.open(PICTURES / name).convert("RGBA")
    base = Image.new("RGBA", im.size, "white")
    base.alpha_composite(im)
    return np.asarray(base.convert("RGB").resize((SIZE, SIZE), Image.LANCZOS)).astype(int)


def classes(rgb):
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    chroma = rgb.max(-1) - rgb.min(-1)
    lum = (r * 3 + g * 6 + b) / 10
    black = (lum < 115) & (chroma < 70)
    green = (g > r + 45) & (g > b + 25) & ~black
    red = (r > 130) & (g < 100) & (b < 100)
    other = ndimage.binary_opening((chroma > 60) & ~green & ~red & ~black, iterations=1)
    return {"black": black, "green": green, "red": red, "other": other}


# --- the skeleton as a graph of paths ----------------------------------------------------------


class Path:
    def __init__(self, pts, a=None, b=None):
        self.pts = pts  # list of (x, y) in mm
        self.a, self.b = a, b  # junction node id at each end, or None for a free end
        self.closed = False

    def length(self):
        return sum(math.dist(p, q) for p, q in zip(self.pts, self.pts[1:], strict=False))


def _walk(comp_pixels):
    """The pixels of one skeleton piece (every pixel has at most two neighbours) in order."""
    pixels = set(comp_pixels)
    near = {
        p: [
            q
            for q in ((p[0] + dx, p[1] + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1))
            if q != p and q in pixels
        ]
        for p in pixels
    }
    ends = [p for p in pixels if len(near[p]) <= 1]
    start = min(ends) if ends else min(pixels)
    order, seen = [start], {start}
    while True:
        options = [q for q in near[order[-1]] if q not in seen]
        if not options:
            return order, bool(ends)
        nxt = min(options, key=lambda q: math.dist(q, order[-1]))
        order.append(nxt)
        seen.add(nxt)


def graph(mask):
    """The skeleton of ``mask`` as paths between junction nodes and free ends."""
    skel = skeletonize(mask)
    count = ndimage.convolve(skel.astype(int), np.ones((3, 3), int), mode="constant") - 1
    junction = skel & (count >= 3)
    jlab, nj = ndimage.label(junction, structure=np.ones((3, 3)))
    nodes = {
        k: tuple(np.array(ndimage.center_of_mass(jlab == k))[::-1] + 0.5) for k in range(1, nj + 1)
    }
    seg_lab, ns = ndimage.label(skel & ~junction, structure=np.ones((3, 3)))
    paths = []
    for k in range(1, ns + 1):
        ys, xs = np.nonzero(seg_lab == k)
        order, has_ends = _walk(zip(ys.tolist(), xs.tolist(), strict=True))
        pts = [(x + 0.5, y + 0.5) for y, x in order]
        ends = []
        for y, x in (order[0], order[-1]):
            around = jlab[max(0, y - 1) : y + 2, max(0, x - 1) : x + 2]
            found = sorted(set(around[around > 0].tolist()))
            ends.append(found[0] if found else None)
        path = Path(pts, ends[0], ends[1] if len(order) > 1 or has_ends else ends[0])
        if not has_ends and len(order) > 2:
            path.closed = True
            path.a = path.b = None
        paths.append(path)
    return paths, nodes


def _direction(path, end, node_pt, reach):
    pts = path.pts if end == "a" else path.pts[::-1]
    far = next((p for p in pts if math.dist(p, node_pt) >= reach), pts[-1])
    d = (far[0] - node_pt[0], far[1] - node_pt[1])
    n = math.hypot(*d) or 1
    return (d[0] / n, d[1] / n)


def clean(paths, nodes, width):
    """Drop short spurs and specks, join paths through junctions that are only bends, and pair the
    straight-on ends of real junctions."""
    paths = [p for p in paths if p.closed or p.length() >= width]
    spur = max(6.0, 0.9 * width)
    changed = True
    while changed:
        changed = False
        degree = {}
        for p in paths:
            for end in (p.a, p.b):
                if end is not None:
                    degree[end] = degree.get(end, 0) + 1
        for p in paths:
            free = (p.a is None) != (p.b is None)
            other = p.b if p.a is None else p.a
            if free and p.length() < spur and degree.get(other, 0) >= 3:
                paths.remove(p)
                changed = True
                break
    changed = True
    while changed:
        changed = False
        for node in sorted({e for p in paths for e in (p.a, p.b) if e is not None}):
            ends = [(p, e) for p in paths for e in "ab" if getattr(p, e) == node]
            pairs = []
            if len(ends) == 2:
                pairs = [(ends[0], ends[1])]
            elif len(ends) >= 3:
                dirs = [_direction(p, e, nodes[node], max(8.0, width)) for p, e in ends]
                free = set(range(len(ends)))
                while True:
                    best = min(
                        (
                            (dirs[i][0] * dirs[j][0] + dirs[i][1] * dirs[j][1], i, j)
                            for i in free
                            for j in free
                            if i < j
                        ),
                        default=None,
                    )
                    if not best or best[0] > -0.6:
                        break
                    pairs.append((ends[best[1]], ends[best[2]]))
                    free -= {best[1], best[2]}
                    if len(free) < 2:
                        break
            if not pairs:
                if len(ends) == 1:  # a node with one path: a free end
                    setattr(ends[0][0], ends[0][1], None)
                    changed = True
                continue
            (p, ep), (q, eq) = pairs[0]
            if p is q:
                p.pts = [*p.pts, p.pts[0]] if ep != eq else p.pts
                p.closed = True
                p.a = p.b = None
            else:
                first = p.pts if ep == "b" else p.pts[::-1]
                second = q.pts if eq == "a" else q.pts[::-1]
                a_end = p.a if ep == "b" else p.b
                b_end = q.b if eq == "a" else q.a
                merged = Path(first + second[1:], a_end, b_end)
                paths.remove(p)
                paths.remove(q)
                paths.append(merged)
            changed = True
            break
    out = []
    for p in paths:
        if p.closed or (p.a is not None and p.a == p.b and len(p.pts) > 8):
            half = len(p.pts) // 2
            # the two halves join at both ends: -1 says "not a free end"
            out += [
                Path(p.pts[: half + 1], -1, -1),
                Path(p.pts[half:] + ([p.pts[0]] if p.pts[-1] != p.pts[0] else []), -1, -1),
            ]
        else:
            out.append(p)
    return out


# --- fitting lines and arcs ---------------------------------------------------------------------


def _smooth(pts, window=7):
    a = np.array(pts, float)
    if len(a) <= window:
        return a
    half = window // 2
    padded = np.vstack([np.repeat(a[:1], half, 0), a, np.repeat(a[-1:], half, 0)])
    kernel = np.ones(window) / window
    out = np.column_stack([np.convolve(padded[:, i], kernel, mode="valid") for i in (0, 1)])
    out[0], out[-1] = a[0], a[-1]
    return out


def _seg_dist(pts, a, b):
    d = b - a
    n = float(d @ d)
    t = np.clip(((pts - a) @ d) / n, 0, 1) if n else np.zeros(len(pts))
    return np.linalg.norm(pts - (a + t[:, None] * d), axis=1)


def _arc(pts, tol):
    if len(pts) < 8:
        return None
    a, c = pts[0], pts[-1]
    b = pts[len(pts) // 2]
    circle = drawing._circle(a.tolist(), b.tolist(), c.tolist())
    if circle is None:
        return None
    cx, cy, r = circle
    if r > 1500 or np.abs(np.linalg.norm(pts - [cx, cy], axis=1) - r).max() > tol:
        return None
    angles = np.unwrap(np.arctan2(pts[:, 1] - cy, pts[:, 0] - cx))
    steps = np.diff(angles)
    if abs(angles[-1] - angles[0]) > math.radians(330) or not (
        np.all(steps >= -0.02) or np.all(steps <= 0.02)
    ):
        return None
    return {"kind": "arc", "points": [a.tolist(), b.tolist(), c.tolist()]}


def fit(pts, tol, width, arcs=True):
    """Lines and arcs through the polyline ``pts`` (an array) within ``tol`` mm; the corners between
    straight pieces are put where their lines meet (the skeleton cuts a corner short)."""
    pieces = []

    def rec(i, j):
        seg = pts[i : j + 1]
        dev = _seg_dist(seg, seg[0], seg[-1])
        if dev.max() <= tol:
            pieces.append((i, j, {"kind": "line", "points": [seg[0].tolist(), seg[-1].tolist()]}))
            return
        arc = _arc(seg, tol) if arcs else None
        if arc:
            pieces.append((i, j, arc))
            return
        k = i + int(np.argmax(dev))
        if k in (i, j):
            k = (i + j) // 2
        rec(i, k)
        rec(k, j)

    rec(0, len(pts) - 1)
    return _corners(pieces, pts, width)


def _tls(points):
    """The line through ``points`` in the least squares sense: (centre, unit direction)."""
    c = points.mean(0)
    return c, np.linalg.svd(points - c)[2][0]


def _corners(pieces, pts, width):
    """Fit each straight piece by least squares away from its corners and put the corner where the two
    lines meet; a run of short pieces between two long straight ones is a rounded corner: replace it."""
    trim = 0.9 * width
    short = [
        shape["kind"] == "line"
        and 0 < n < len(pieces) - 1
        and math.dist(*shape["points"]) < 1.3 * width
        for n, (_, _, shape) in enumerate(pieces)
    ]
    lines = []
    for n, (i, j, shape) in enumerate(pieces):
        if shape["kind"] != "line" or short[n]:
            lines.append(None)
            continue
        seg = pts[i : j + 1]
        along = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(seg, axis=0), axis=1))])
        keep = np.ones(len(seg), bool)
        if n > 0:
            keep &= along >= trim
        if n < len(pieces) - 1:
            keep &= along <= along[-1] - trim
        lines.append(_tls(seg[keep]) if keep.sum() >= 4 else _tls(seg))
    out = [dict(shape, points=[list(p) for p in shape["points"]]) for _, _, shape in pieces]

    def meet(a, b):
        (c1, d1), (c2, d2) = lines[a], lines[b]
        cross = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(cross) < math.sin(math.radians(8)):
            return None
        t = ((c2[0] - c1[0]) * d2[1] - (c2[1] - c1[1]) * d2[0]) / cross
        return c1 + t * d1

    drop = set()
    n = 0
    while n < len(pieces) - 1:
        m = n + 1
        while m < len(pieces) and short[m]:
            m += 1
        if m < len(pieces) and lines[n] is not None and lines[m] is not None:
            corner = meet(n, m)
            old = np.array(out[n]["points"][-1])
            if (
                corner is not None
                and np.linalg.norm(corner - old) <= 3 * width
                and (corner >= 0).all()
                and (corner <= SIZE).all()
            ):
                out[n]["points"][-1] = out[m]["points"][0] = corner.tolist()
                drop |= set(range(n + 1, m))
        n = m
    return [shape for k, shape in enumerate(out) if k not in drop]


# --- shapes from the picture --------------------------------------------------------------------


def _clip(pts, box=SIZE):
    """``pts`` cut where the path leaves the tile, ending on the border."""
    out = []
    for p, q in zip(pts, [*pts[1:], None], strict=True):
        inside = 0 <= p[0] <= box and 0 <= p[1] <= box
        if inside:
            out.append(p)
        if q is None:
            break
        if inside != (0 <= q[0] <= box and 0 <= q[1] <= box):
            a, b = (p, q) if inside else (q, p)
            t = min(
                (
                    (edge - a[axis]) / (b[axis] - a[axis])
                    for axis in (0, 1)
                    for edge in (0, box)
                    if b[axis] != a[axis] and 0 <= (edge - a[axis]) / (b[axis] - a[axis]) <= 1
                ),
                default=0,
            )
            hit = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            if inside:
                out.append(hit)
                break
            out = [hit]
    return out


def _norm_end(pt, sides):
    """Put a path end that is on the border exactly on it, and on a joined side's middle if near it."""
    x, y = (min(max(v, 0.0), float(SIZE)) for v in pt)
    x = 0 if x <= 0.6 else SIZE if x >= SIZE - 0.6 else x
    y = 0 if y <= 0.6 else SIZE if y >= SIZE - 0.6 else y
    if (
        y in (0, SIZE)
        and ("north" if y == 0 else "south") in sides
        and abs(x - SIZE / 2) <= EDGE_SNAP_MM
    ):
        x = SIZE / 2
    if (
        x in (0, SIZE)
        and ("west" if x == 0 else "east") in sides
        and abs(y - SIZE / 2) <= EDGE_SNAP_MM
    ):
        y = SIZE / 2
    return (x, y)


def _extend_free_end(pts, mask, width):
    """A free end inside the tile: the picture's black ends somewhere along the end's direction; put the
    end where its round cap (half a width) reaches that edge: further on or further back."""
    a = np.array(pts[-1], float)
    b = np.array(pts[max(0, len(pts) - 8)], float)
    d = a - b
    n = np.linalg.norm(d)
    if n < 1e-6:
        return pts
    d /= n
    reach = 0.0
    while reach < width * 2:
        q = a + d * (reach + 1)
        xi, yi = int(q[0]), int(q[1])
        if not (
            0 <= xi < SIZE and 0 <= yi < SIZE
        ):  # the black runs on to the border: the line reaches it
            t = min(
                (
                    (edge - a[axis]) / d[axis]
                    for axis in (0, 1)
                    for edge in (0, SIZE)
                    if d[axis] and (edge - a[axis]) / d[axis] > 0
                ),
                default=0.0,
            )
            return [*pts[:-1], tuple(a + d * t)]
        if not mask[yi, xi]:
            break
        reach += 1
    move = reach - width / 2
    if move >= 0:
        return [*pts[:-1], tuple(a + d * move)]
    out = [tuple(p) for p in pts]
    left = -move
    while len(out) > 2 and math.dist(out[-1], out[-2]) <= left:
        left -= math.dist(out[-1], out[-2])
        out.pop()
    last, prev = np.array(out[-1]), np.array(out[-2])
    step = (prev - last) / (np.linalg.norm(prev - last) or 1)
    out[-1] = tuple(last + step * left)
    return out


def trace_lines(mask, width, sides, tol, arcs=True):
    paths, nodes = graph(mask)
    shapes = []
    for p in clean(paths, nodes, width):
        pts = p.pts
        if len(pts) < 2:
            continue
        pts = _clip(pts)
        if len(pts) < 2:
            continue
        pts[0] = _norm_end(pts[0], sides)
        pts[-1] = _norm_end(pts[-1], sides)
        for end in (0, 1):
            tip = pts[0] if end == 0 else pts[-1]
            free = p.a is None if end == 0 else p.b is None
            if free and 0 < tip[0] < SIZE and 0 < tip[1] < SIZE:
                pts = pts[::-1] if end == 0 else pts
                pts = _extend_free_end(pts, mask, width)
                pts = pts[::-1] if end == 0 else pts
        pts[0], pts[-1] = _norm_end(pts[0], sides), _norm_end(pts[-1], sides)
        arr = _smooth(pts, 5)
        shapes += fit(arr, tol, width, arcs)
    for s in shapes:
        s["width"], s["colour"] = width, drawing.BLACK
    return straighten(add_edge_stubs([s for s in shapes if _long_enough(s)], sides))


def straighten(shapes, degrees=2.0):
    """Make the lines that are within ``degrees`` of horizontal or vertical exactly so (the committee's tiles
    are square), moving the shared corners with them; a line end on the border keeps its place."""
    ids: dict = {}
    coords: list = []
    ends = []
    for shape in shapes:
        pair = []
        for k in (0, len(shape["points"]) - 1):
            key = tuple(round(v, 3) for v in shape["points"][k])
            if key not in ids:
                ids[key] = len(coords)
                coords.append(list(shape["points"][k]))
            pair.append(ids[key])
        ends.append(pair)
    slope = math.tan(math.radians(degrees))
    for shape, (a, b) in zip(shapes, ends, strict=True):
        if shape["kind"] != "line":
            continue
        (x0, y0), (x1, y1) = coords[a], coords[b]
        for axis, along in ((1, abs(x1 - x0)), (0, abs(y1 - y0))):
            if abs(coords[a][axis] - coords[b][axis]) <= slope * along:
                fixed = next(
                    (coords[v][axis] for v in (a, b) if coords[v][1 - axis] in (0, SIZE)), None
                )
                value = (coords[a][axis] + coords[b][axis]) / 2 if fixed is None else fixed
                coords[a][axis] = coords[b][axis] = value
    for shape, (a, b) in zip(shapes, ends, strict=True):
        shape["points"][0] = [round(v, 1) for v in coords[a]]
        shape["points"][-1] = [round(v, 1) for v in coords[b]]
    return shapes


def _long_enough(shape):
    pts = shape["points"]
    return math.dist(pts[0], pts[-1]) >= 1.0 and (shape["kind"] == "line" or drawing._circle(*pts))


def _ends(shape):
    pts = shape["points"]
    return [(0, pts[0]), (len(pts) - 1, pts[-1])]


def add_edge_stubs(shapes, sides):
    """The committee's paths join the middle of every side in ``sides``: where the traced line stops short
    of one (the picture's line runs along the border, or ends a few mm from it) move the nearest free end
    onto the middle, or join the two with a short stub."""
    mid = {"north": (150, 0), "south": (150, SIZE), "west": (0, 150), "east": (SIZE, 150)}
    try:
        have = {
            (e["side"])
            for e in connections.design_edges(
                {"kind": "drawing", "shapes": drawing.canonical_shapes(shapes)}
            )
        }
    except drawing.DrawingError:
        return shapes
    ends = [
        (i, k, tuple(pt))
        for i, shape in enumerate(shapes)
        for k, pt in _ends(shape)
        if 0.6 < pt[0] < SIZE - 0.6
        and 0.6 < pt[1] < SIZE - 0.6
        and not any(
            j != i and math.dist(pt, q) < 1.5
            for j, other in enumerate(shapes)
            for _, q in _ends(other)
        )
    ]
    out = [dict(s, points=[list(p) for p in s["points"]]) for s in shapes]
    for side in sorted(sides - have):
        if not ends:
            break
        i, k, pt = min(ends, key=lambda e: math.dist(e[2], mid[side]))
        gap = math.dist(pt, mid[side])
        if gap <= 6:
            out[i]["points"][k] = list(mid[side])
        elif gap <= 40:
            out.append(
                {
                    "kind": "line",
                    "width": shapes[0]["width"],
                    "colour": drawing.BLACK,
                    "points": [list(mid[side]), list(pt)],
                }
            )
        ends = [e for e in ends if e[:2] != (i, k)]
    return out


def render_lines(shapes, width, scale=4):
    """The black pixels of ``shapes`` as a 300 x 300 boolean array (round ends, as the SVG draws them)."""
    img = Image.new("L", (SIZE * scale, SIZE * scale), 0)
    d = ImageDraw.Draw(img)
    for s in shapes:
        if s["kind"] in ("line", "arc", "polyline"):
            pts = [(x * scale, y * scale) for x, y in drawing.flatten(s)]
            w = s.get("width", width) * scale
            d.line(pts, fill=255, width=max(1, round(w)), joint="curve")
            for x, y in pts[:: max(1, len(pts) - 1)] if len(pts) > 2 else pts:
                d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=255)
    small = img.resize((SIZE, SIZE), Image.BOX)
    return np.asarray(small) >= 128


def iou(a, b):
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 1.0


def estimate_width(mask):
    skel = skeletonize(mask)
    dist = ndimage.distance_transform_edt(mask)
    values = dist[skel & mask]
    return float(2 * np.median(values)) if len(values) else 15.0


def blobs(mask):
    """The boxes (x0, y0, x1, y1) of the green blobs of ``mask``."""
    lab, n = ndimage.label(mask)
    boxes = []
    for k in range(1, n + 1):
        ys, xs = np.nonzero(lab == k)
        if len(xs) >= 80:
            boxes.append(
                (float(xs.min()), float(ys.min()), float(xs.max() + 1), float(ys.max() + 1))
            )
    return boxes


def red_areas(mask):
    """Polygons (lists of points) for the connected red regions, a rectangle when the region is one."""
    lab, n = ndimage.label(mask)
    areas = []
    for k in range(1, n + 1):
        region = lab == k
        if region.sum() < 150:
            continue
        ys, xs = np.nonzero(region)
        x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
        if region.sum() >= 0.96 * (x1 - x0) * (y1 - y0):
            areas.append([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
            continue
        contour = max(find_contours(np.pad(region, 1).astype(float), 0.5), key=len)
        poly = approximate_polygon(contour, 1.5)[:-1]
        areas.append([[float(x - 1), float(y - 1)] for y, x in poly])
    return areas


def area_shape(polygon, colour):
    return {
        "kind": "area",
        "colour": colour,
        "width": 0,
        "points": [[float(x), float(y)] for x, y in polygon],
    }


def marker_shape(centre, angle):
    return {
        "kind": "marker",
        "colour": drawing.MARKER_GREEN,
        "points": [list(centre)],
        "angle": angle,
    }


# --- one tile -----------------------------------------------------------------------------------


def marker_options(box, lines, tracks, junctions):
    """``{angle: marker}``: for each way a marker can face, where in the picture's green blob a 25 mm
    marker of that angle reads as beside a line (the pictures draw markers larger than the rules' 25 mm;
    the drawing keeps the rule's size). Preferred: touching a line, then nearest the junction."""
    x0, y0, x1, y1 = box
    half = drawing.MARKER_MM / 2

    def span(lo, hi):
        return (lo + half, hi - half) if hi - lo > 2 * half else ((lo + hi) / 2,) * 2

    (xa, xb), (ya, yb) = span(x0, x1), span(y0, y1)
    geoms = [drawing.flatten(s) for s in lines]
    spots = []
    for x in np.arange(xa, xb + 0.01, 1.0):
        for y in np.arange(ya, yb + 0.01, 1.0):
            near = min(connections._nearest((x, y), g)[0] for g in geoms)
            jd = min((math.dist((x, y), j) for j in junctions), default=0.0)
            spots.append(
                (
                    (
                        round(near / 3),
                        round(jd, 1),
                        abs(x - (x0 + x1) / 2) + abs(y - (y0 + y1) / 2),
                    ),
                    (float(x), float(y)),
                )
            )
    spots.sort()
    options = {}
    for angle in drawing.MARKER_ANGLES:
        for _, centre in spots:
            m = marker_shape(centre, angle)
            owner = min(
                tracks, key=lambda t, c=centre: min(connections._nearest(c, g)[0] for g in t.geoms)
            )
            if connections._marker_turn(m, owner):
                options[angle] = m
                break
    return options


def _marker_choices(lines, boxes, paths, role):
    """The markers (a blob may need one per branch it sits beside) that give the committee's routes, or
    None. Tries the fewest markers first."""
    import itertools

    base = drawing.canonical_shapes(lines)
    tracks = connections._tracks(base)
    junctions = markers._junctions([(s, drawing.flatten(s)) for s in base if drawing.is_track(s)])
    candidates = []
    for box in boxes:
        options = list(marker_options(box, lines, tracks, junctions).values())
        if not options:
            return None
        candidates.append(
            [
                list(c)
                for r in range(1, len(options) + 1)
                for c in itertools.combinations(options, r)
            ]
        )
    for combo in sorted(itertools.product(*candidates), key=lambda c: sum(len(x) for x in c)):
        marks = [m for subset in combo for m in subset]
        design = {
            "kind": "drawing",
            "role": role,
            "shapes": drawing.canonical_shapes([*lines, *marks]),
        }
        if connections.design_paths(design) == paths:
            return marks
    return None


def candidates(black, est, sides):
    """Fits of the black pixels, best first: ``[(iou, tolerance, width, lines)]``. A fit that overlaps
    well enough ranks by how few shapes it needs (the simplest drawing that matches), the others by overlap."""
    found = []
    for tol in TOLERANCES:
        for arcs in (True, False):
            lines = trace_lines(black, est, sides, tol, arcs)
            if not lines:
                continue
            best = None
            for width in sorted(
                {round(est + d, 1) for d in (-2, -1.5, -1, -0.5, 0, 0.5, 1, 1.5, 2)}
            ):
                if width < 4:
                    continue
                for s in lines:
                    s["width"] = width
                score = iou(render_lines(lines, width), black)
                if best is None or score > best[0] + 1e-9:
                    best = (
                        score,
                        tol,
                        width,
                        [dict(s, points=[list(p) for p in s["points"]]) for s in lines],
                    )
            found.append(best)
    return sorted(found, key=lambda c: (c[0] < GOOD_IOU, len(c[3]) if c[0] >= GOOD_IOU else -c[0]))


def accept(entry, lines, score, role, centres, areas):
    """``(shapes, None)`` when the drawing passes every check, else ``(None, reason)``."""
    paths = entry["paths"]
    try:
        marks = _marker_choices(lines, centres, paths, role) if centres else []
        if marks is None:
            return (
                None,
                "the green markers cannot give the committee's routes with one marker per branch",
            )
        shapes = drawing.canonical_shapes([*areas, *marks, *lines])
    except drawing.DrawingError as error:
        return None, f"the fitted shapes are not a valid drawing: {error}"
    design = {"kind": "drawing", "role": role, "shapes": shapes}
    want = connections.design_edges({"kind": "picture", "paths": paths})
    got = connections.design_edges(design)
    if entry["id"] in PICTURE_WINS:
        problems = connections.check_design(design)
        return (None, problems[0]) if problems else (shapes, None)
    if got != want:
        edges = lambda e: [(p["side"], p["at"]) for p in e]  # noqa: E731
        return (
            None,
            f"its edge points {edges(got)} are not the side middles {edges(want)} the committee's paths join",
        )
    if connections.design_paths(design) != paths:
        return None, "its routes differ from the committee's paths"
    if problems := connections.check_design(design):
        return None, problems[0]
    return shapes, None


def convert(entry):
    """``(shapes, role, iou, note)``: the drawing of one tile and how well it matches, or
    ``(None, None, iou, reason)`` when the tile stays a picture."""
    if entry["id"] in KEEP:
        return None, None, None, KEEP[entry["id"]]
    rgb = load(entry["image"])
    cls = classes(rgb)
    if cls["other"].sum() > 120:
        return None, None, None, "it has colours other than black, green and red"
    sides = {SIDE_OF[s] for pair in entry["paths"].items() for s in pair if s in SIDE_OF}
    role = entry.get("role", "normal")  # the role is the file's data, never found by name
    centres = blobs(cls["green"])
    areas = [*ROLE_MARKS.get(role, []), *(area_shape(p, "#c00000") for p in red_areas(cls["red"]))]
    black = cls["black"]
    est = estimate_width(black) if black.sum() else 15.0
    fits = [f for f in candidates(black, est, sides) if f[0] >= IOU_MIN]
    if not fits:
        return (
            None,
            None,
            0.0,
            f"no fit of lines and arcs overlaps the picture by {IOU_MIN} or more",
        )
    reason = None
    for score, tol, width, lines in fits:
        shapes, why = accept(entry, lines, score, role, centres, areas)
        if shapes:
            return shapes, role, score, f"{len(shapes)} shapes, width {width:g} mm, fit {tol:g} mm"
        reason = reason or why
    return None, None, fits[0][0], reason


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--only", help="comma separated tile names")
    args.add_argument("--write", action="store_true")
    opts = args.parse_args()
    data = json.loads(BUNDLED.read_text(encoding="utf-8"))
    only = set(opts.only.split(",")) if opts.only else None
    done, kept = [], []
    for n, entry in enumerate(data["tiles"]):
        if "id" not in entry:  # a tile added by hand: the next id, which is never used again (D91)
            entry = data["tiles"][n] = {
                "id": f"rcj-line-{data['next_id']:03d}",
                "version": 1,
                **entry,
            }
            data["next_id"] += 1
        if only and entry["name"] not in only:
            continue
        before = {k: entry.get(k) for k in CONTENT}
        for stale in ("shapes", "iou"):  # the role stays: it is the file's data
            entry.pop(stale, None)
        shapes, role, score, note = convert(entry)
        if shapes is None:
            kept.append((entry["name"], score, note))
            _bump(entry, before)
            print(
                f"PICTURE  {entry['name']:10} {'' if score is None else f'{score:.3f}'}  {note}",
                flush=True,
            )
            continue
        entry["role"] = role
        entry["shapes"] = shapes
        entry["iou"] = round(score, 3)
        _bump(entry, before)
        done.append((entry["name"], score, note))
        print(f"DRAWING  {entry['name']:10} {score:.3f}  {note}", flush=True)
    print(f"\n{len(done)} converted, {len(kept)} stay pictures")
    if opts.write:
        write(data, done, kept)


#: What a tile's ``version`` counts: a change here is a new version, whatever the measured ``iou``.
CONTENT = ("name", "image", "links", "paths", "role", "shapes")


def _bump(entry, before):
    """A tile whose content changed gets the next version (its ``id`` never changes)."""
    if {k: entry.get(k) for k in CONTENT} != before:
        entry["version"] += 1


def write(data, done, kept):
    data["version"] = 4
    head = {k: v for k, v in data.items() if k != "tiles"}
    rows = [json.dumps(e, separators=(", ", ": ")) for e in data["tiles"]]
    BUNDLED.write_text(
        json.dumps(head, indent=2)[:-2]
        + ',\n  "tiles": [\n    '
        + ",\n    ".join(rows)
        + "\n  ]\n}\n",
        encoding="utf-8",
    )
    report = [
        "# Tile pictures converted to drawings (D78)",
        "",
        "`scripts/convert_tile_pictures.py` traced each shipped tile picture, fitted lines and arcs, drew the shapes",
        "again and compared them with the picture. A conversion is kept when the black pixels overlap with IoU of at",
        f"least {IOU_MIN}, the edge points are exactly the side middles the committee's `paths` name, the routes are the",
        "committee's `paths`, and the drawing has no problem (three tiles follow the picture instead, see Notes). Other tiles stay pictures.",
        "",
        f"**{len(done)} of {len(done) + len(kept)} tiles became drawings; {len(kept)} stay pictures.**",
        "",
        "## Stay pictures",
        "",
        "| Tile | IoU | Why |",
        "|---|---|---|",
        *[f"| {n} | {'' if s is None else f'{s:.2f}'} | {why} |" for n, s, why in kept],
        "",
        "## Notes",
        "",
        "- **The picture wins (organizer's decision):** for tile-41, tile-55 and exit the committee's `paths` disagree with",
        "  the picture. They are converted from the picture: the edge points and routes are the drawing's own, and only",
        "  the overlap with the picture and the drawing's own checks are required.",
        "  - **tile-41**: a T whose stem reaches the top edge (the old `paths` listed only left and right).",
        "  - **tile-55**: a T whose line starts inside the tile and reaches only the bottom edge (the old `paths` also joined the top): a drawing with one connection.",
        "  - **exit**: the finish tile, an end-role drawing with one connection (the bottom edge) and its red bar.",
        "- **Not shipped (D90)**: the seesaw (an element placed on a straight line) and ev1 to ev3 (the zone is its walls).",
        "- **Roles and ids (D89, D91)**: every tile has a stable `id` and a `version` in the file; a tile's role is its own data. The finish tile `exit` has role end, tile-55 (the start tile) role start, with a green square where its line begins so that it looks different from a normal tile (`ROLE_MARKS`).",
        "- Markers are drawn at the rules' 25 mm; the pictures draw them from 25 to 64 mm. A green blob that sits beside two",
        "  branches (a corner of an intersection) becomes one marker per branch, so the drawing's routes are the",
        "  committee's `paths`.",
        "- The gap rule of `connections.py` changed with this conversion: the committee's gaps are up to 22 cm, so the",
        "  limit went from 10 to 25 cm; ends are paired when they face each other (not nearest first); a dash between two",
        "  gaps and a loop with a gap in it are gaps too.",
        "- Lines are drawn with round ends; a few tiles with square ends (the dashes of tile-11) lose a corner of IoU.",
        "",
        "## Converted",
        "",
        "| Tile | IoU | Shapes |",
        "|---|---|---|",
        *[f"| {n} | {s:.3f} | {note} |" for n, s, note in done],
        "",
    ]
    REPORT.write_text("\n".join(report), encoding="utf-8")


if __name__ == "__main__":
    main()
