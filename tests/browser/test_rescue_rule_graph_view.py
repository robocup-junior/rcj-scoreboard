"""Browser checks for the rule graph canvas as a viewport: zoom, pan, multi-select, duplicate, palette.

One test per area, one editor page per test: each stage starts from `rg.bare_canvas`, which resets the draft,
the view, the selection and the undo steps, so the stages stay independent and a failure names its stage in the
traceback comment."""

import json
import math
import re
import time
from urllib.parse import urlparse

from playwright.sync_api import expect

from tests.browser import rule_graph as rg
from tests.browser.picklist import pick

LINK = {
    "id": "l1",
    "type": "number",
    "from": {"node": "a", "port": "value"},
    "to": {"node": "b", "port": "in"},
}


def _scroll_settled(page, frames=10):
    """Wait until the page's scroll position has not changed for ``frames`` animation frames: the
    browser's smooth scroll after a focus is over (a condition, not a fixed pause)."""
    page.evaluate(
        """(frames) => new Promise((resolve) => {
            let last = [scrollX, scrollY], still = 0;
            const tick = () => {
                const now = [scrollX, scrollY];
                still = now[0] === last[0] && now[1] === last[1] ? still + 1 : 0;
                last = now;
                if (still >= frames) resolve(); else requestAnimationFrame(tick);
            };
            requestAnimationFrame(tick);
        })""",
        frames,
    )


def _assert_inside(rects, box):
    assert min(r["x"] for r in rects) >= box["x"] - 1
    assert min(r["y"] for r in rects) >= box["y"] - 1
    assert max(r["x"] + r["width"] for r in rects) <= box["x"] + box["width"] + 1
    assert max(r["y"] + r["height"] for r in rects) <= box["y"] + box["height"] + 1


def _inside_canvas(page, node_id):
    box = rg.canvas_box(page)
    n = page.locator(f"#rg-node-{node_id}").bounding_box()
    assert box["x"] <= n["x"] and n["x"] + n["width"] <= box["x"] + box["width"]
    assert box["y"] <= n["y"] and n["y"] + n["height"] <= box["y"] + box["height"]


def _slow_scripts(page, seconds: float = 0.15):
    """Serve the editor's scripts one by one with a pause between them: the browser paints (and measures the
    canvas) in between, as it does when a busy runner is slow to answer."""

    def pause(route):
        time.sleep(seconds)
        route.continue_()

    page.route("**/static/js/rule_graph_*.js", pause)


def _drag_head(page, head, dx, dy):
    """Press near the head's left edge and drag by (dx, dy) screen px in three moves."""
    box = head.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 20 + dx / 2, box["y"] + 5 + dy / 2, steps=4)
    page.mouse.move(box["x"] + 20 + dx, box["y"] + 5 + dy, steps=4)
    page.mouse.up()


def test_zoom_with_wheel_keys_buttons_fit_and_touch(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)

    # Stage wheel: zooms around the pointer, the page stays put; Ctrl+wheel is a pinch and zooms too.
    rg.three_nodes(page)
    box = rg.canvas_box(page)
    px, py = box["x"] + 100, box["y"] + 60  # on node a
    under = page.evaluate("([x, y]) => RuleGraph.view.toGraph(x, y)", [px, py])
    scroll = page.evaluate("[scrollX, scrollY]")
    rg.wheel(page, px, py, -300)
    assert rg.zoom(page) > 1.1
    after = page.evaluate("([x, y]) => RuleGraph.view.toGraph(x, y)", [px, py])
    rg.near(after["x"], under["x"], 1)
    rg.near(after["y"], under["y"], 1)
    node = page.locator("#rg-node-a").bounding_box()
    assert (
        node["x"] <= px <= node["x"] + node["width"]
        and node["y"] <= py <= node["y"] + node["height"]
    )
    assert page.evaluate("[scrollX, scrollY]") == scroll
    k = rg.zoom(page)
    page.keyboard.down("Control")
    page.mouse.wheel(0, 20)
    page.keyboard.up("Control")
    assert rg.zoom(page) < k
    assert page.evaluate("[scrollX, scrollY]") == scroll

    # Stage notch: a plain wheel notch is a modest step, the same with Ctrl; a small pinch zooms finely.
    rg.three_nodes(page)
    x, y = rg.canvas_centre(page)
    rg.wheel(page, x, y, 100)  # one mouse wheel notch
    plain = rg.zoom(page)
    assert 0.5 < plain < 0.95  # 0.0015 a pixel, not the 0.01 of a pinch
    page.evaluate("RuleGraph.view.zoomTo(1)")
    page.keyboard.down("Control")
    page.mouse.wheel(0, 100)
    page.keyboard.up("Control")
    rg.near(rg.zoom(page), plain, 0.001)  # the same step with Ctrl held
    page.evaluate("RuleGraph.view.zoomTo(1)")
    page.evaluate(
        "document.getElementById('rg-canvas').addEventListener('wheel', (e) => { window.__dy = e.deltaY; }, true)"
    )
    page.keyboard.down("Control")
    page.mouse.wheel(0, 20)  # a pinch: small deltas zoom 0.01 a pixel
    page.keyboard.up("Control")
    delta = page.evaluate("window.__dy")  # the browser may scale what was sent
    assert 0 < delta < 50
    rg.near(rg.zoom(page), math.exp(-0.01 * delta), 0.001)

    # Stage outside: a wheel outside the canvas scrolls the page and leaves the zoom alone.
    page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
    k = rg.zoom(page)
    toolbar = page.locator("[data-rg-toolbar]").bounding_box()  # above the canvas, outside it
    page.mouse.move(toolbar["x"] + toolbar["width"] / 2, toolbar["y"] + toolbar["height"] / 2)
    page.mouse.wheel(0, 400)
    page.wait_for_function("window.scrollY > 100")
    assert rg.zoom(page) == k

    # Stage limits: zoom stops at 10 and 200 percent and the buttons say so.
    rg.three_nodes(page)
    x, y = rg.canvas_centre(page)
    rg.wheel(page, x, y, -5000)
    assert rg.zoom(page) == 2
    expect(page.get_by_role("button", name="Zoom 200%. Reset to 100%")).to_have_text("200%")
    expect(page.get_by_role("button", name="Zoom in")).to_be_disabled()
    rg.wheel(page, x, y, 9000)
    assert rg.zoom(page) == 0.1
    expect(page.get_by_role("button", name="Zoom 10%. Reset to 100%")).to_have_text("10%")
    expect(page.get_by_role("button", name="Zoom out")).to_be_disabled()

    # Stage keys: + - 0 zoom the focused canvas, and a node inside it has the keys as well.
    rg.three_nodes(page)
    page.locator("#rg-canvas").focus()
    page.keyboard.press("+")
    rg.near(rg.zoom(page), 1.25, 0.001)
    page.keyboard.press("=")
    rg.near(rg.zoom(page), 1.5625, 0.001)
    page.keyboard.press("-")
    page.keyboard.press("-")
    rg.near(rg.zoom(page), 1, 0.001)
    page.keyboard.press("-")
    page.keyboard.press("0")
    assert rg.zoom(page) == 1
    page.locator("#rg-node-a").focus()
    page.keyboard.press("+")
    rg.near(rg.zoom(page), 1.25, 0.001)

    # Stage buttons: zoom in / out / reset and Fit with a far node: every node ends up inside.
    rg.far_canvas(page)
    page.get_by_role("button", name="Zoom in").click()
    page.get_by_role("button", name="Zoom in").click()
    rg.near(rg.zoom(page), 1.5625, 0.001)
    page.get_by_role("button", name="Zoom out").click()
    rg.near(rg.zoom(page), 1.25, 0.001)
    page.get_by_role("button", name="Zoom 125%. Reset to 100%").click()
    assert rg.zoom(page) == 1
    page.get_by_role("button", name="Fit").click()
    assert 0.1 <= rg.zoom(page) < 1
    _assert_inside(
        [el.bounding_box() for el in page.locator(".rg-node").all()], rg.canvas_box(page)
    )

    # Stage small fit: a small graph fits at 100 percent and stays centred.
    rg.three_nodes(page)
    page.evaluate("RuleGraph.view.set(-500, -500, 0.3)")
    page.get_by_role("button", name="Fit").click()
    assert rg.zoom(page) == 1  # never blown up
    box = rg.canvas_box(page)
    rects = [el.bounding_box() for el in page.locator(".rg-node").all()]
    left = min(r["x"] for r in rects) - box["x"]
    right = box["x"] + box["width"] - max(r["x"] + r["width"] for r in rects)
    rg.near(left, right, 2)

    # Stage touch: two fingers pan and pinch, one finger is left to the page.
    rg.three_nodes(page)
    assert page.locator("#rg-canvas").evaluate("(c) => getComputedStyle(c).touchAction") == "pan-y"
    box = rg.canvas_box(page)
    cx, cy = box["x"] + 200, box["y"] + 200
    # Synthetic touch events: they reach the same handlers as a real gesture.
    result = page.evaluate(
        """([cx, cy]) => {
            const canvas = document.getElementById("rg-canvas");
            const touch = (id, x, y) => new Touch({identifier: id, target: canvas, clientX: x, clientY: y});
            const fire = (type, list) => {
                const e = new TouchEvent(type, {touches: list, changedTouches: list, bubbles: true, cancelable: true});
                canvas.dispatchEvent(e);
                return e.defaultPrevented;
            };
            const out = {};
            const under = RuleGraph.view.toGraph(cx + 50, cy);
            // One finger: the page keeps the gesture.
            fire("touchstart", [touch(1, cx, cy)]);
            out.one = fire("touchmove", [touch(1, cx, cy + 40)]);
            fire("touchend", []);
            // Two fingers 100 px apart, then 200 px apart and 100 px to the right.
            fire("touchstart", [touch(1, cx, cy), touch(2, cx + 100, cy)]);
            out.two = fire("touchmove", [touch(1, cx + 100, cy), touch(2, cx + 300, cy)]);
            out.k = RuleGraph.view.get().k;
            out.moved = RuleGraph.view.toGraph(cx + 200, cy);
            out.under = under;
            fire("touchend", []);
            return out;
        }""",
        [cx, cy],
    )
    assert result["one"] is False
    assert result["two"] is True
    rg.near(result["k"], 2, 0.01)
    # The point between the fingers stayed between them.
    rg.near(result["moved"]["x"], result["under"]["x"], 0.5)
    rg.near(result["moved"]["y"], result["under"]["y"], 0.5)

    # Stage taller canvas (last: it changes the canvas height): the middle of the view stays in the middle.
    rg.two_nodes(page)
    rg.show(page, "b")
    before = page.evaluate("RuleGraph.view.centre()")
    height = rg.canvas_box(page)["height"]
    page.evaluate(f"document.getElementById('rg-canvas').style.height = '{height + 200}px'")
    page.wait_for_function(
        f"document.getElementById('rg-canvas').getBoundingClientRect().height > {height + 100}"
    )
    # That read forces the new layout before any frame is drawn; the canvas's ResizeObserver, which
    # moves the view to keep its middle, only runs in the next frame.
    rg.frames(page)
    after = page.evaluate("RuleGraph.view.centre()")
    rg.near(after["x"], before["x"], 2)
    rg.near(after["y"], before["y"], 2)


def test_the_view_is_kept_per_rule_set_and_a_big_graph_opens_fitted(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)
    page.evaluate("document.getElementById('rg-canvas').style.height = '520px'")
    page.wait_for_function("localStorage.getItem('rcj:rule-graph:size:2') !== null")
    page.reload()
    page.wait_for_function("window.RuleGraph")
    key = f"rcj:rule-graph:view:{urlparse(page.url).path}"  # the editor's own address
    assert page.evaluate("(k) => sessionStorage.getItem(k)", key) is None
    first = rg.view(page)
    assert first["k"] < 1  # the starting graph is wider than the canvas
    _assert_inside(
        [el.bounding_box() for el in page.locator(".rg-node").all()], rg.canvas_box(page)
    )
    # Zoom and pan; they are stored for this rule set only and come back after a reload.
    graph_before = rg.graph(page)
    x, y = rg.canvas_centre(page)
    rg.wheel(page, x, y, -400)
    page.locator("#rg-canvas").focus()
    page.keyboard.press("ArrowLeft")
    mine = rg.view(page)
    assert mine["k"] > first["k"]
    assert rg.graph(page) == graph_before  # the view is not part of the graph
    keys = page.evaluate(
        "Object.keys(sessionStorage).filter((k) => k.startsWith('rcj:rule-graph:view:'))"
    )
    assert keys == [key]
    stored = json.loads(page.evaluate("(k) => sessionStorage.getItem(k)", key))
    for name in ("x", "y", "k"):
        rg.near(stored[name], mine[name], 0.2)  # stored rounded to 0.1 px and 0.001
    _slow_scripts(page)
    page.reload()
    rg.frames(page)
    # Exactly what was stored: not refitted, and not moved when the canvas then took its saved size.
    assert rg.view(page) == stored


def test_pan_and_keyboard_focus_move_the_view_not_the_page(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)

    # Stage arrow keys: pan the focused canvas by 60 (Shift: 300) and the page stays put.
    rg.three_nodes(page)
    page.locator(
        "#rg-canvas"
    ).focus()  # may scroll the canvas into view (smoothly); the keys must not
    _scroll_settled(page)
    scroll = page.evaluate("[scrollX, scrollY]")
    start = rg.view(page)
    page.keyboard.press("ArrowRight")
    rg.near(rg.view(page)["x"], start["x"] - 60, 0.01)
    page.keyboard.press("ArrowDown")
    rg.near(rg.view(page)["y"], start["y"] - 60, 0.01)
    page.keyboard.press("Shift+ArrowLeft")
    rg.near(rg.view(page)["x"], start["x"] - 60 + 300, 0.01)
    page.keyboard.press("ArrowUp")
    rg.near(rg.view(page)["y"], start["y"], 0.01)
    assert page.evaluate("[scrollX, scrollY]") == scroll
    assert rg.zoom(page) == 1

    # Stage left drag on empty canvas: pans, keeps the selection, a click (even a wobble) clears it.
    head_a = rg.far_canvas(page)
    head_a.click()
    box = rg.canvas_box(page)
    x, y = box["x"] + box["width"] - 120, box["y"] + box["height"] - 120  # a free spot
    canvas = page.locator("#rg-canvas")
    assert canvas.evaluate("(c) => getComputedStyle(c).cursor") == "grab"
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 60, y - 40, steps=4)
    assert canvas.evaluate("(c) => getComputedStyle(c).cursor") == "grabbing"
    page.mouse.move(x - 120, y - 80, steps=4)
    page.mouse.up()
    view = rg.view(page)
    rg.near(view["x"], -120, 0.5)
    rg.near(view["y"], -80, 0.5)
    # The canvas is a viewport: it has nothing to scroll.
    assert canvas.evaluate(
        "(c) => c.scrollWidth <= c.clientWidth && c.scrollHeight <= c.clientHeight"
    )
    expect(page.locator("#rg-node-a")).to_have_attribute("aria-current", "true")
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 2, y + 1)
    page.mouse.up()
    expect(page.locator("#rg-node-a")).not_to_have_attribute("aria-current", "true")
    assert rg.view(page) == view
    assert rg.selected_ids(page) == []

    # Stage left drag on a node: moves the node and does not pan.
    head_a = rg.far_canvas(page)
    before = rg.view(page)
    head_a.scroll_into_view_if_needed()
    box = head_a.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 10)
    page.mouse.down()
    page.mouse.move(box["x"] + 20, box["y"] + 70, steps=4)
    page.mouse.up()
    assert rg.view(page) == before
    assert rg.positions(page)["a"][1] > 40

    # Stage middle drag: pans from over a node, moves nothing, no browser autoscroll.
    head_a = rg.far_canvas(page)
    page.evaluate(
        "document.addEventListener('mousedown', (e) => { window.__middleDown = e.defaultPrevented; })"
    )
    positions = rg.positions(page)
    head_a.scroll_into_view_if_needed()
    box = head_a.bounding_box()
    x, y = box["x"] + 20, box["y"] + 10
    page.mouse.move(x, y)
    page.mouse.down(button="middle")
    page.mouse.move(x - 60, y - 40, steps=4)
    page.mouse.move(x - 120, y - 80, steps=4)
    page.mouse.up(button="middle")
    view = rg.view(page)
    assert view["x"] <= -100 and view["y"] <= -60
    assert page.evaluate("window.__middleDown") is True
    assert rg.positions(page) == positions
    expect(page.locator("#rg-dialog")).to_be_hidden()
    expect(page.locator("#rg-node-a")).not_to_have_attribute("aria-current", "true")

    # Stage focus pans: Tab to a far node pans the view to it, neither page nor canvas scrolls.
    rg.far_canvas(page)
    page.locator("#rg-node-b").focus()
    scroll = page.evaluate("[scrollX, scrollY]")
    assert not page.locator("#rg-node-far").evaluate(
        "(e) => { const r = e.getBoundingClientRect(), c = document.getElementById('rg-canvas').getBoundingClientRect();"
        " return r.right < c.right && r.bottom < c.bottom; }"
    )
    page.keyboard.press("Tab")  # the next node in the tab order
    _scroll_settled(page)  # the browser scrolls the page smoothly after the focus
    assert page.evaluate("document.activeElement.id") == "rg-node-far"
    _inside_canvas(page, "far")
    assert page.evaluate("[scrollX, scrollY]") == scroll
    assert (
        page.evaluate(
            "(() => { const c = document.getElementById('rg-canvas'); return c.scrollLeft + c.scrollTop; })()"
        )
        == 0
    )

    # Stage page follows: the page scrolls only as far as the focused node needs.
    rg.far_canvas(page)
    page.locator("#rg-node-b").focus()
    # The canvas's lower edge 150 px below the window's: the node the view pans to sits below it too.
    page.evaluate(
        "window.scrollTo({top: scrollY + document.getElementById('rg-canvas').getBoundingClientRect().bottom"
        " - innerHeight - 150, behavior: 'instant'})"
    )
    scroll = page.evaluate("scrollY")
    page.keyboard.press("Tab")
    _scroll_settled(page)
    assert page.evaluate("document.activeElement.id") == "rg-node-far"
    n = page.locator("#rg-node-far").bounding_box()
    assert n["y"] >= 0 and n["y"] + n["height"] <= page.evaluate("innerHeight")
    # Not to the bottom of the page, where the browser aims (it does not know the view panned).
    assert 100 < page.evaluate("scrollY") - scroll < 300

    # Stage problem pans: choosing a problem pans to a node that is out of view.
    rg.bare_canvas(page, [("far", "number", 1700, 1100)])
    page.evaluate("RuleGraph.update((g) => { g.nodes.find((n) => n.id === 'far').settings = {}; })")
    page.get_by_role("list", name="Problems").get_by_role("button", name="needs a number").click()
    _inside_canvas(page, "far")


def test_selection_multi_move_keyboard_moves_and_undo(host_page, smoke):
    page = host_page
    rg.open_wide(page, smoke)

    # Stage drag at 50%: a wire and a node follow the pointer by graph px, the wire ends on the moved ports.
    head_a, _, _ = rg.three_nodes(page)
    page.evaluate("RuleGraph.view.set(0, 0, 0.5)")
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    rg.link_to_count(page, 1)
    _drag_head(page, head_a, 60, 40)  # 60 and 40 screen px: 120 and 80 graph px
    page.wait_for_function("RuleGraph.state.graph.nodes.find((n) => n.id === 'a').pos.x > 100")
    assert rg.positions(page)["a"] == (140, 120)
    link = page.locator(".rg-link-line").first
    end = link.evaluate(
        "(p) => { const pt = p.getPointAtLength(0).matrixTransform(p.getScreenCTM()); return [pt.x, pt.y]; }"
    )
    dot = rg.port(page, "a", "value").bounding_box()
    rg.near(end[0], dot["x"] + dot["width"] / 2, 2)
    rg.near(end[1], dot["y"] + dot["height"] / 2, 2)

    # Stage two selected: dragging one moves both, one undo restores both, a second finds nothing.
    head_a, head_b, _ = rg.three_nodes(page)
    page.evaluate("RuleGraph.view.set(0, 0, 0.5)")
    before = rg.positions(page)
    head_a.click()
    head_b.click(modifiers=["Shift"])
    assert rg.selected_ids(page) == ["a", "b"]
    _drag_head(page, head_a, 50, 30)  # 50 and 30 screen px: 100 and 60 graph px
    after = rg.positions(page)
    assert after["a"] == (before["a"][0] + 100, before["a"][1] + 60)
    assert after["b"] == (before["b"][0] + 100, before["b"][1] + 60)
    assert after["c"] == before["c"] and after["final"] == before["final"]
    assert rg.selected_ids(page) == ["a", "b"]
    page.keyboard.press("Control+z")
    assert rg.positions(page) == before
    expect(page.locator("#rg-hint")).to_have_text("Undid the move.")
    page.keyboard.press("Control+z")
    expect(page.locator("#rg-hint")).to_have_text("Nothing to undo.")
    assert rg.positions(page) == before

    # Stage outside the selection: a node that is not selected moves alone.
    head_a, head_b, head_c = rg.three_nodes(page)
    head_a.click()
    head_b.click(modifiers=["Shift"])
    before = rg.positions(page)
    box = head_c.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 50, box["y"] + 5, steps=4)
    page.mouse.up()
    after = rg.positions(page)
    assert after["c"][0] > before["c"][0]
    assert after["a"] == before["a"] and after["b"] == before["b"]

    # Stage band: Shift+drag on empty space selects what it touches; another band adds to it.
    rg.three_nodes(page)
    box = rg.canvas_box(page)
    x0, y0 = box["x"] + 5, box["y"] + 5
    page.keyboard.down("Shift")
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x0 + 300, y0 + 80, steps=4)
    expect(page.locator(".rg-band")).to_be_visible()
    # A corner of b is enough: it is touched, not contained.
    page.mouse.move(box["x"] + 400, y0 + 120, steps=4)
    page.mouse.up()
    page.keyboard.up("Shift")
    expect(page.locator(".rg-band")).to_be_hidden()
    assert rg.selected_ids(page) == ["a", "b"]
    expect(page.locator(".rg-node.is-selected")).to_have_count(2)
    expect(page.locator("#rg-hint")).to_have_text("Selected 2 items.")
    page.keyboard.down("Shift")
    page.mouse.move(box["x"] + 5, box["y"] + 300)
    page.mouse.down()
    page.mouse.move(box["x"] + 120, box["y"] + 380, steps=4)
    page.mouse.up()
    page.keyboard.up("Shift")
    assert sorted(rg.selected_ids(page)) == ["a", "b", "c"]
    # Nothing moved, panned or opened.
    assert rg.positions(page)["a"] == (20, 40)
    assert rg.view(page) == {"x": 0, "y": 0, "k": 1}
    expect(page.locator("#rg-dialog")).to_be_hidden()

    # Stage arrow keys: move every selected node, a burst is one undo step, only `pos` changes.
    head_a, head_b, _ = rg.three_nodes(page)
    before = rg.positions(page)
    graph_before = rg.stripped(rg.graph(page))
    head_a.click()
    head_b.click(modifiers=["Shift"])
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Shift+ArrowDown")
    after = rg.positions(page)
    for node in "ab":
        assert after[node] == (before[node][0] + 20, before[node][1] + 50)
    assert after["c"] == before["c"]
    assert rg.stripped(rg.graph(page)) == graph_before  # the server sees nothing to save
    page.keyboard.press("Control+z")
    assert rg.positions(page) == before
    page.keyboard.press("Control+z")
    expect(page.locator("#rg-hint")).to_have_text("Nothing to undo.")

    # Stage corner: arrow keys never push a node out of the graph's corner.
    head_a, _, _ = rg.three_nodes(page)
    head_a.click()
    for _i in range(3):
        page.keyboard.press("Shift+ArrowLeft")
    assert rg.positions(page)["a"][0] == 0

    # Stage Shift+Space: adds the focused node to the selection, plain Space and Ctrl+Space do not.
    rg.three_nodes(page)
    page.locator("#rg-node-a").focus()  # a focused node is selected, alone
    assert rg.selected_ids(page) == ["a"]
    page.keyboard.press(" ")  # plain Space on a node does nothing
    page.keyboard.press("Tab")
    assert rg.selected_ids(page) == ["b"]
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Space")  # starts adding: a stays selected
    assert rg.selected_ids(page) == ["a"]
    page.keyboard.press("Tab")  # b is focused, the selection is kept
    assert rg.selected_ids(page) == ["a"]
    page.keyboard.press("Shift+Space")
    assert rg.selected_ids(page) == ["a", "b"]
    page.keyboard.press("Tab")
    page.keyboard.press("Control+Space")  # Ctrl+Space is not a selection key (macOS keeps it)
    assert rg.selected_ids(page) == ["a", "b"]
    page.keyboard.press("Shift+Space")
    assert rg.selected_ids(page) == ["a", "b", "c"]
    page.keyboard.press("Shift+Space")  # takes it out again ...
    assert rg.selected_ids(page) == ["a", "b"]
    assert page.evaluate("document.activeElement.id") == "rg-node-c"  # ... and focus stays on c
    expect(page.locator("#rg-node-a")).to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-node-b")).to_have_attribute("aria-current", "true")
    page.locator("#rg-node-c .rg-node-head").click()  # a click ends adding: c alone
    assert rg.selected_ids(page) == ["c"]

    # Stage adding ends: Tab keeps adding, leaving the canvas ends it; Ctrl+D copies what is selected.
    rg.three_nodes(page)
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Shift+Space")
    page.keyboard.press("Tab")  # Tab between nodes keeps adding
    page.keyboard.press("Shift+Space")
    assert rg.selected_ids(page) == ["a", "b"]
    page.keyboard.press("Control+d")  # the selection the user sees: both copied
    assert len(rg.graph(page)["nodes"]) == 3 + 1 + 2  # three, the Final score, two copies
    page.keyboard.press("Control+z")
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Shift+Space")
    page.get_by_role("button", name="Fit", exact=True).focus()  # focus leaves the canvas
    page.locator("#rg-node-b").focus()
    assert rg.selected_ids(page) == ["b"]  # focusing b selects it alone again
    page.keyboard.press("Control+d")
    assert len(rg.graph(page)["nodes"]) == 3 + 1 + 1


def _wired(page):
    """a (Number, labelled), b (Round) and x (Number) with a -> b and x -> b."""
    rg.bare_canvas(
        page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("x", "number", 20, 330)]
    )
    page.evaluate(
        """() => RuleGraph.update((g) => {
            const a = g.nodes.find((n) => n.id === "a");
            a.label = "Cap";
            a.settings = {value: "7"};
        })"""
    )
    page.evaluate(
        "(links) => RuleGraph.update((g) => { g.links = links; })",
        [LINK, {**LINK, "id": "l2", "from": {"node": "x", "port": "value"}}],
    )
    rg.link_to_count(page, 2)
    return [page.locator(f"#rg-node-{i} .rg-node-head") for i in "abx"]


def test_duplicate_copies_settings_and_inner_links_but_never_the_final_score_or_a_bind(
    host_page, smoke
):
    page = host_page
    rg.open_wide(page, smoke)

    # Stage Ctrl+D: copies the selection with settings and inner links, one undo takes it all away.
    head_a, head_b, _ = _wired(page)
    before = rg.graph(page)
    page.evaluate(
        "document.addEventListener('keydown', (e) => { window.__prevented = e.defaultPrevented; })"
    )
    head_a.click()
    head_b.click(modifiers=["Shift"])
    assert rg.selected_ids(page) == ["a", "b"]
    page.keyboard.press("Control+d")
    assert page.evaluate("window.__prevented") is True  # no bookmark dialog
    graph = rg.graph(page)
    new = [n for n in graph["nodes"] if n["id"] not in {m["id"] for m in before["nodes"]}]
    assert len(new) == 2
    copy_a, copy_b = new
    assert (copy_a["type"], copy_b["type"]) == ("number", "round")
    assert copy_a["label"] == "Cap" and copy_a["settings"] == {"value": "7"}
    assert copy_a["pos"] == {"x": 60, "y": 80} and copy_b["pos"] == {"x": 370, "y": 80}
    originals = {n["id"]: n for n in before["nodes"]}
    assert graph["nodes"][: len(before["nodes"])] == before["nodes"]  # the originals did not change
    # Change the copy's setting in the page: the original keeps its own.
    page.evaluate(
        "(id) => RuleGraph.update((g) => { g.nodes.find((n) => n.id === id).settings.value = '9'; })",
        copy_a["id"],
    )
    changed = {n["id"]: n for n in rg.graph(page)["nodes"]}
    assert changed[copy_a["id"]]["settings"] == {"value": "9"}
    assert changed["a"]["settings"] == originals["a"]["settings"] == {"value": "7"}
    # a -> b was copied between the copies; x -> b (x was not selected) was not.
    added = [link for link in graph["links"] if link["id"] not in {"l1", "l2"}]
    assert [(link["from"]["node"], link["to"]["node"]) for link in added] == [
        (copy_a["id"], copy_b["id"])
    ]
    assert len(graph["links"]) == 3
    assert rg.selected_ids(page) == [copy_a["id"], copy_b["id"]]
    expect(page.locator(f'[id="rg-node-{copy_a["id"]}"]')).to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-hint")).to_have_text("Duplicated 2 nodes.")
    page.keyboard.press("Control+z")
    assert rg.graph(page) == before
    assert rg.selected_ids(page) == []
    expect(page.locator("#rg-hint")).to_have_text("Undid the duplicate.")

    # Stage button: the Duplicate button follows the selection.
    head_a, _, _ = _wired(page)
    button = page.get_by_role("button", name="Duplicate", exact=True)
    expect(button).to_be_disabled()
    head_a.click()
    expect(button).to_be_enabled()
    button.click()
    expect(page.locator("#rg-hint")).to_have_text("Duplicated Cap.")
    assert len(rg.graph(page)["nodes"]) == 5
    assert len(rg.selected_ids(page)) == 1 and rg.selected_ids(page)[0] not in ("a", "b", "x")
    page.locator("#rg-canvas").click(position={"x": 5, "y": 5})
    expect(button).to_be_disabled()

    # Stage final score: it is never copied, alone or among others.
    head_a, _, _ = _wired(page)
    final = page.locator("#rg-node-final .rg-node-head")
    final.click()
    page.keyboard.press("Control+d")
    expect(page.locator("#rg-hint")).to_have_text("The final score node cannot be duplicated")
    assert len(rg.graph(page)["nodes"]) == 4
    head_a.click()
    final.click(modifiers=["Shift"])
    page.keyboard.press("Control+d")
    expect(page.locator("#rg-hint")).to_contain_text("The final score node cannot be duplicated")
    nodes = rg.graph(page)["nodes"]
    assert len(nodes) == 5
    assert [n["type"] for n in nodes].count("final") == 1

    # Stage bind: a copy loses the input bind and gets the "no binds" note.
    rg.bare_canvas(page, [("a", "count", 20, 40)])
    page.evaluate(
        "RuleGraph.update((g) => { g.nodes.find((n) => n.id === 'a').binds = 'line.lops_evac'; })"
    )
    page.locator("#rg-node-a .rg-node-head").click()

    def checked_copy(r):
        if r.request.method != "POST" or "action=check" not in (r.request.post_data or ""):
            return False
        return any(p["code"] == "no-binds" and p["nodes"] != ["a"] for p in r.json()["problems"])

    with page.expect_response(checked_copy) as answer:
        page.keyboard.press("Control+d")
    nodes = rg.graph(page)["nodes"]
    copy = nodes[-1]
    assert copy["id"] != "a" and copy["binds"] == ""
    assert next(n for n in nodes if n["id"] == "a")["binds"] == "line.lops_evac"
    notes = [p for p in answer.value.json()["problems"] if p["code"] == "no-binds"]
    assert [p["nodes"] for p in notes] == [[copy["id"]]]
    assert "is not linked to a field of the judge screen" in notes[0]["message"]


def _centre_of(page, node_id):
    return rg.centre(page.locator(f'[id="rg-node-{node_id}"]'))


def test_the_palette_adds_nodes_by_click_drop_and_keyboard_and_tidy_up_lays_them_out(
    host_page, smoke
):
    page = host_page
    rg.open_wide(page, smoke)

    # Stage keyboard add: Enter on a palette button adds the node, selects and focuses it, the problems change.
    before = len(rg.graph(page)["nodes"])
    problem_count = page.locator("#rg-problem-count").inner_text()
    rg.palette_row(page, "Round").focus()
    page.keyboard.press("Enter")
    graph = rg.graph(page)
    assert len(graph["nodes"]) == before + 1
    added = graph["nodes"][-1]
    assert added["type"] == "round"
    assert "pos" in added
    node = page.locator(f"#rg-node-{added['id']}")
    expect(node).to_be_focused()
    expect(node).to_have_attribute("role", "group")
    expect(node).to_have_attribute("aria-label", re.compile(r"^Round, .*problem"))
    assert page.evaluate("RuleGraph.state.selection.id") == added["id"]
    # An unwired Round feeds nothing and misses its input: the list changes. Its two ports show at once.
    expect(node.locator(".rg-port")).to_have_count(2)
    expect(page.locator("#rg-problem-count")).not_to_have_text(problem_count)
    expect(
        page.get_by_role("list", name="Problems")
        .get_by_role("button", name="Round", exact=False)
        .first
    ).to_be_visible()

    # Stage click: a palette click adds the node at the middle of the view, and again after a pan and zoom.
    rg.bare_canvas(page, [("a", "number", 20, 40)])
    page.evaluate(
        """() => {
            const c = document.getElementById("rg-canvas"), k = 0.75;
            RuleGraph.view.set(c.clientWidth / 2 - 1200 * k, c.clientHeight / 2 - 800 * k, k);
        }"""
    )
    rg.palette_row(page, "Number").click()
    node = rg.graph(page)["nodes"][-1]
    cx, cy = rg.canvas_centre(page)
    nx, ny = _centre_of(page, node["id"])
    rg.near(nx, cx, 12)
    rg.near(ny, cy, 12)
    assert rg.selected_ids(page) == [node["id"]]
    expect(page.locator(f'[id="rg-node-{node["id"]}"]')).to_be_focused()
    # After a pan and a zoom, the next click follows the view; it takes a free spot beside the first.
    x, y = rg.canvas_centre(page)
    rg.wheel(page, x + 150, y + 90, -400)
    page.evaluate("RuleGraph.select(null)")  # nothing selected: the middle of the view again
    page.locator("#rg-canvas").focus()
    page.keyboard.press("ArrowLeft")
    rg.palette_row(page, "Round").click()
    second = rg.graph(page)["nodes"][-1]
    cx, cy = rg.canvas_centre(page)
    nx, ny = _centre_of(page, second["id"])
    assert abs(nx - cx) < 400 and abs(ny - cy) < 300
    first, again = (
        page.locator(f'[id="rg-node-{i}"]').bounding_box() for i in (node["id"], second["id"])
    )
    assert (
        again["x"] >= first["x"] + first["width"]
        or first["x"] >= again["x"] + again["width"]
        or again["y"] >= first["y"] + first["height"]
        or first["y"] >= again["y"] + again["height"]
    )

    # Stage drop: a palette button dropped on the canvas lands on the drop point, at 100% and at 50%.
    # The palette and the "Not saved yet" note sit above the canvas: a tall window keeps button and drop in one screen.
    page.set_viewport_size({"width": 1600, "height": 1500})
    page.evaluate("scrollTo(0, 0)")
    rg.bare_canvas(page, [("a", "number", 20, 40)])
    assert rg.palette_row(page, "Round").get_attribute("draggable") == "true"
    rg.palette_row(page, "Round").drag_to(
        page.locator("#rg-canvas"), target_position={"x": 700, "y": 300}
    )
    node = rg.graph(page)["nodes"][-1]
    assert node["type"] == "round"
    box = rg.canvas_box(page)
    nx, ny = _centre_of(page, node["id"])
    rg.near(nx, box["x"] + 700, 12)
    rg.near(ny, box["y"] + 300, 12)
    assert rg.selected_ids(page) == [node["id"]]
    page.evaluate("RuleGraph.view.set(-100, -50, 0.5)")
    rg.palette_row(page, "Number").drag_to(
        page.locator("#rg-canvas"), target_position={"x": 600, "y": 200}
    )
    last = rg.graph(page)["nodes"][-1]
    assert last["type"] == "number"
    nx, ny = _centre_of(page, last["id"])
    rg.near(nx, box["x"] + 600, 8)
    rg.near(ny, box["y"] + 200, 8)
    rg.near(last["pos"]["x"] + 100, (600 + 100) / 0.5, 2)
    page.set_viewport_size(rg.VIEWPORT)

    # Stage questions fold: question ports fold behind a row and long labels are cut. A scoring node is
    # injected into the Rescue editor (its check complains about the scope; the drawing does not care).
    rg.bare_canvas(page, [])
    page.evaluate(
        """() => RuleGraph.update((g) => g.nodes.push({
            id: "a1", type: "assessed", label: "Safety", pos: {x: 40, y: 40},
            settings: {part: "document:1", questions: [
              {key: "q1", label: "A very long question text that is cut", top: "10"},
              {key: "q2", label: "Two", top: "5"}]}}))"""
    )
    page.wait_for_function("'a1' in RuleGraph.state.ports")
    node = page.locator(rg.node("a1"))
    expect(node.locator(".rg-port")).to_have_count(3)  # all questions, maximum, on-time factor
    expect(node.locator(".rg-stem")).to_have_count(
        3
    )  # outputs always have room: each keeps its pin
    fold = node.get_by_role("button", name="Questions (2)")
    expect(fold).to_have_attribute("aria-expanded", "false")
    fold.focus()
    page.keyboard.press("Enter")
    expect(node.locator(".rg-port")).to_have_count(5)
    expect(node.get_by_role("button", name="Questions (2)")).to_have_attribute(
        "aria-expanded", "true"
    )
    long_port = node.locator('[data-port="q.q1"]')
    expect(long_port.locator(".rg-port-label")).to_have_text("A very long questio…")
    expect(long_port).to_have_attribute("title", "A very long question text that is cut")
    assert rg.graph(page)["nodes"][-1]["open"] is True

    # Stage tidy up: Tab and Enter on the palette (the new node takes the focus), Tidy up lays a reversed
    # chain out left to right in one undo step.
    rg.bare_canvas(page, [("a", "number", 600, 40), ("b", "round", 20, 40)])
    final = next(n["id"] for n in rg.graph(page)["nodes"] if n["type"] == "final")
    page.evaluate(
        """(final) => RuleGraph.update((g) => g.links.push(
            {id: "l1", type: "number", from: {node: "a", port: "value"}, to: {node: "b", port: "in"}},
            {id: "l2", type: "number", from: {node: "b", port: "out"}, to: {node: final, port: "score"}}))""",
        final,
    )
    page.locator("[data-rg-palette] .rg-chip").first.focus()
    page.keyboard.press("Tab")  # its info button
    page.keyboard.press("Tab")
    wanted = page.evaluate("document.activeElement.dataset.type")
    page.keyboard.press("Enter")
    added = rg.graph(page)["nodes"][-1]
    assert added["type"] == wanted
    expect(page.locator(rg.node(added["id"]))).to_be_focused()

    def xs():
        return {
            n["id"]: n["pos"]["x"] for n in rg.graph(page)["nodes"] if n["id"] in ("a", "b", final)
        }

    start = xs()
    assert start["a"] > start["b"]  # the chain starts out backwards
    tidy_button = page.get_by_role("button", name="Tidy up")
    tidy_button.click()
    tidy = xs()
    assert tidy["a"] < tidy["b"] < tidy[final]
    page.keyboard.press("Control+z")
    assert xs() == start  # one undo step puts every node back
    tidy_button.click()
    assert xs() == tidy
    tidy_button.click()
    assert xs() == tidy  # a second Tidy changes nothing

    # Stage list fields (was its own test): a List with a choice field shows its ports after Apply.
    list_id = rg.add_from_palette(page, "List")
    list_node = page.locator(rg.node(list_id))
    expect(list_node.locator(".rg-port")).to_have_count(0)
    dialog = rg.open_pop_up(page, list_id)
    field = dialog.locator('[data-field="fields"]')
    field.locator(":scope > [data-rows-add]").click()
    row = field.locator("tbody[data-rows] > tr[data-row]").first
    row.locator(':scope > [data-col="key"] input').fill("kind")
    row.locator(':scope > [data-col="label"] input').fill("Kind")
    # The options only matter for a choice: hidden until the row's kind is one.
    options_cell = row.locator(':scope > [data-col="options"]')
    expect(options_cell).to_be_hidden()
    pick(row.locator(':scope > [data-col="kind"]'), value="choice")
    expect(options_cell).to_be_visible()
    for _ in range(3):
        options_cell.locator("[data-rows-add]").click()
    options = options_cell.locator("tr[data-row]")
    expect(options).to_have_count(3)
    options.nth(1).get_by_role("button", name="Remove row").click()
    expect(options).to_have_count(2)
    options_cell.locator("[data-rows-add]").click()  # a row added after a removal gets a new index
    expect(options).to_have_count(3)
    ids = dialog.evaluate(
        "d => [...d.querySelectorAll('[id]')].map((e) => e.id).filter((id) => id)"
    )
    assert len(ids) == len(set(ids))
    options.nth(1).get_by_role("button", name="Remove row").click()
    for i, (key, label) in enumerate([("live", "Live"), ("dead", "Dead")]):
        options.nth(i).locator('[data-col="key"] input').fill(key)
        options.nth(i).locator('[data-col="label"] input').fill(label)
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    (stored,) = rg.settings(page, list_id)["fields"]
    assert (stored["key"], stored["label"], stored["kind"]) == ("kind", "Kind", "choice")
    assert stored["options"] == [{"key": "live", "label": "Live"}, {"key": "dead", "label": "Dead"}]
    # One yes / no column per option, drawn on the node as soon as the server has described them.
    expect(list_node.locator(".rg-port")).to_have_count(2)
    expect(list_node.locator(".rg-port-label")).to_have_text(["Kind: Live", "Kind: Dead"])
    expect(list_node.locator(".rg-rowmark")).to_have_count(2)
