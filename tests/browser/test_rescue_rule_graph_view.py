"""Browser checks for the rule graph canvas as a viewport: zoom, pan, multi-select, duplicate, palette."""

import json
import math
import time

import pytest
from playwright.sync_api import expect

from tests.browser import rule_graph as rg

# A canvas as roomy as a desktop's, so everything below fits without scrolling the page.
VIEWPORT = {"width": 1600, "height": 1000}
LINK = {
    "id": "l1",
    "type": "number",
    "from": {"node": "a", "port": "value"},
    "to": {"node": "b", "port": "in"},
}


@pytest.fixture
def editor(host_page, smoke):
    page = host_page
    page.set_viewport_size(VIEWPORT)
    rule_set = rg.open_editor(page, smoke)
    page.locator("#rg-canvas").scroll_into_view_if_needed()
    return page, rule_set


def _box(page):
    return page.locator("#rg-canvas").bounding_box()


def _k(page) -> float:
    return rg.view(page)["k"]


def _positions(page) -> dict:
    return {n["id"]: (n["pos"]["x"], n["pos"]["y"]) for n in rg.graph(page)["nodes"]}


def _three(page):
    """Number a and Round b side by side, Number c below, the Final score right of c; view at 100%."""
    rg.bare_canvas(
        page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("c", "number", 20, 330)]
    )
    return [page.locator(f"#rg-node-{i} .rg-node-head") for i in "abc"]


def _link(page, *links):
    page.evaluate("(links) => RuleGraph.update((g) => { g.links = links; })", list(links))
    page.wait_for_function(f"RuleGraph.state.graph.links.length === {len(links)}")


def _wheel(page, x, y, delta):
    page.mouse.move(x, y)
    page.mouse.wheel(0, delta)


def _near(a: float, b: float, tolerance: float = 1.5):
    assert abs(a - b) <= tolerance, f"{a} is not within {tolerance} of {b}"


def _ids(page) -> list[str]:
    return page.evaluate("RuleGraph.state.selected.map((s) => s.id)")


def _slow_scripts(page, seconds: float = 0.15):
    """Serve the editor's scripts one by one with a pause between them: the browser paints (and measures the
    canvas) in between, as it does when a busy runner is slow to answer."""

    def pause(route):
        time.sleep(seconds)
        route.continue_()

    page.route("**/static/js/rule_graph_*.js", pause)


def _settled(page):
    """Two frames on: every ResizeObserver callback for the layout so far has run."""
    page.evaluate("new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


# ---- zoom --------------------------------------------------------------------------------------------


def test_the_wheel_zooms_around_the_pointer_and_the_page_stays_put(editor):
    page, _ = editor
    _three(page)
    box = _box(page)
    px, py = box["x"] + 100, box["y"] + 60  # on node a
    under = page.evaluate("([x, y]) => RuleGraph.view.toGraph(x, y)", [px, py])
    scroll = page.evaluate("[scrollX, scrollY]")
    _wheel(page, px, py, -300)
    assert _k(page) > 1.1
    after = page.evaluate("([x, y]) => RuleGraph.view.toGraph(x, y)", [px, py])
    _near(after["x"], under["x"], 1)
    _near(after["y"], under["y"], 1)
    node = page.locator("#rg-node-a").bounding_box()
    assert (
        node["x"] <= px <= node["x"] + node["width"]
        and node["y"] <= py <= node["y"] + node["height"]
    )
    assert page.evaluate("[scrollX, scrollY]") == scroll
    # Ctrl+wheel is a trackpad pinch: it zooms too, with small deltas.
    k = _k(page)
    page.keyboard.down("Control")
    page.mouse.wheel(0, 20)
    page.keyboard.up("Control")
    assert _k(page) < k
    assert page.evaluate("[scrollX, scrollY]") == scroll


def test_a_ctrl_wheel_notch_zooms_one_plain_step_and_a_small_pinch_zooms_finely(editor):
    page, _ = editor
    _three(page)
    x, y = rg.canvas_centre(page)
    _wheel(page, x, y, 100)  # one mouse wheel notch
    plain = _k(page)
    assert (
        0.5 < plain < 0.95
    )  # a plain notch is a modest step (0.0015 a pixel, not the 0.01 of a pinch)
    page.evaluate("RuleGraph.view.zoomTo(1)")
    page.keyboard.down("Control")
    page.mouse.wheel(0, 100)
    page.keyboard.up("Control")
    _near(_k(page), plain, 0.001)  # the same step with Ctrl held
    page.evaluate("RuleGraph.view.zoomTo(1)")
    page.evaluate(
        "document.getElementById('rg-canvas').addEventListener('wheel', (e) => { window.__dy = e.deltaY; }, true)"
    )
    page.keyboard.down("Control")
    page.mouse.wheel(0, 20)  # a pinch: small deltas zoom 0.01 a pixel
    page.keyboard.up("Control")
    delta = page.evaluate("window.__dy")  # the browser may scale what was sent
    assert 0 < delta < 50
    _near(_k(page), math.exp(-0.01 * delta), 0.001)


def test_a_wheel_outside_the_canvas_scrolls_the_page(editor):
    page, _ = editor
    page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
    k = _k(page)
    toolbar = page.locator("[data-rg-toolbar]").bounding_box()  # above the canvas, outside it
    page.mouse.move(toolbar["x"] + toolbar["width"] / 2, toolbar["y"] + toolbar["height"] / 2)
    page.mouse.wheel(0, 400)
    page.wait_for_function("window.scrollY > 100")
    assert _k(page) == k


def test_zoom_stops_at_10_and_200_percent(editor):
    page, _ = editor
    _three(page)
    x, y = rg.canvas_centre(page)
    _wheel(page, x, y, -5000)
    assert _k(page) == 2
    expect(page.get_by_role("button", name="Zoom 200%. Reset to 100%")).to_have_text("200%")
    expect(page.get_by_role("button", name="Zoom in")).to_be_disabled()
    _wheel(page, x, y, 9000)
    assert _k(page) == 0.1
    expect(page.get_by_role("button", name="Zoom 10%. Reset to 100%")).to_have_text("10%")
    expect(page.get_by_role("button", name="Zoom out")).to_be_disabled()


def test_plus_minus_and_zero_zoom_the_focused_canvas(editor):
    page, _ = editor
    _three(page)
    page.locator("#rg-canvas").focus()
    page.keyboard.press("+")
    _near(_k(page), 1.25, 0.001)
    page.keyboard.press("=")
    _near(_k(page), 1.5625, 0.001)
    page.keyboard.press("-")
    page.keyboard.press("-")
    _near(_k(page), 1, 0.001)
    page.keyboard.press("-")
    page.keyboard.press("0")
    assert _k(page) == 1
    # A node has the keys as well (focus is inside the canvas).
    page.locator("#rg-node-a").focus()
    page.keyboard.press("+")
    _near(_k(page), 1.25, 0.001)


def test_the_zoom_buttons_and_fit(editor):
    page, _ = editor
    rg.bare_canvas(
        page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("far", "number", 1700, 1100)]
    )
    page.get_by_role("button", name="Zoom in").click()
    page.get_by_role("button", name="Zoom in").click()
    _near(_k(page), 1.5625, 0.001)
    page.get_by_role("button", name="Zoom out").click()
    _near(_k(page), 1.25, 0.001)
    page.get_by_role("button", name="Zoom 125%. Reset to 100%").click()
    assert _k(page) == 1
    page.get_by_role("button", name="Fit").click()
    k = _k(page)
    assert 0.1 <= k < 1
    box = _box(page)
    for el in page.locator(".rg-node").all():
        n = el.bounding_box()
        assert n["x"] >= box["x"] - 1 and n["y"] >= box["y"] - 1
        assert n["x"] + n["width"] <= box["x"] + box["width"] + 1
        assert n["y"] + n["height"] <= box["y"] + box["height"] + 1


def test_a_small_graph_fits_at_100_percent_and_stays_centred(editor):
    page, _ = editor
    _three(page)
    page.evaluate("RuleGraph.view.set(-500, -500, 0.3)")
    page.get_by_role("button", name="Fit").click()
    assert _k(page) == 1  # never blown up
    box = _box(page)
    rects = [el.bounding_box() for el in page.locator(".rg-node").all()]
    left = min(r["x"] for r in rects) - box["x"]
    right = box["x"] + box["width"] - max(r["x"] + r["width"] for r in rects)
    _near(left, right, 2)


def _assert_inside(rects, box):
    assert min(r["x"] for r in rects) >= box["x"] - 1
    assert min(r["y"] for r in rects) >= box["y"] - 1
    assert max(r["x"] + r["width"] for r in rects) <= box["x"] + box["width"] + 1
    assert max(r["y"] + r["height"] for r in rects) <= box["y"] + box["height"] + 1


def test_a_big_graph_opens_fitted_and_the_view_is_kept_per_rule_set(editor):
    page, rule_set = editor
    page.get_by_role("button", name="Full width").click()
    page.wait_for_function("localStorage.getItem('rcj:rule-graph:size:2') !== null")
    page.reload()
    page.wait_for_function("window.RuleGraph")
    assert page.evaluate(f"sessionStorage.getItem('rcj:rule-graph:view:{rule_set.pk}')") is None
    first = rg.view(page)
    assert first["k"] < 1  # the starting graph is wider than the canvas
    box = _box(page)
    rects = [el.bounding_box() for el in page.locator(".rg-node").all()]
    _assert_inside(rects, box)
    # Zoom and pan; they are stored for this rule set only and come back after a reload.
    graph_before = rg.graph(page)
    x, y = rg.canvas_centre(page)
    _wheel(page, x, y, -400)
    page.locator("#rg-canvas").focus()
    page.keyboard.press("ArrowLeft")
    mine = rg.view(page)
    assert mine["k"] > first["k"]
    assert rg.graph(page) == graph_before  # the view is not part of the graph
    keys = page.evaluate(
        "Object.keys(sessionStorage).filter((k) => k.startsWith('rcj:rule-graph:view:'))"
    )
    assert keys == [f"rcj:rule-graph:view:{rule_set.pk}"]
    stored = json.loads(
        page.evaluate(f"sessionStorage.getItem('rcj:rule-graph:view:{rule_set.pk}')")
    )
    for name in ("x", "y", "k"):
        _near(stored[name], mine[name], 0.2)  # stored rounded to 0.1 px and 0.001
    _slow_scripts(page)
    page.reload()
    _settled(page)
    # Exactly what was stored: not refitted, and not moved when the canvas then took its saved size.
    assert rg.view(page) == stored


def test_full_width_keeps_the_middle_of_the_view_in_the_middle(editor):
    page, _ = editor
    page.set_viewport_size({"width": 1920, "height": 1000})  # room for the editor to widen
    rg.bare_canvas(page, [("a", "number", 20, 40), ("b", "round", 330, 40)])
    rg.show(page, "b")
    before = page.evaluate("RuleGraph.view.centre()")
    width = _box(page)["width"]
    page.get_by_role("button", name="Full width").click()
    page.wait_for_function(
        f"document.getElementById('rg-canvas').getBoundingClientRect().width > {width + 100}"
    )
    # That read forces the new layout before any frame is drawn; the canvas's ResizeObserver, which
    # moves the view to keep its middle, only runs in the next frame.
    _settled(page)
    after = page.evaluate("RuleGraph.view.centre()")
    _near(after["x"], before["x"], 2)
    _near(after["y"], before["y"], 2)


# ---- pan ---------------------------------------------------------------------------------------------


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


def test_the_arrow_keys_pan_the_focused_canvas_and_the_page_stays_put(editor):
    page, _ = editor
    _three(page)
    page.locator(
        "#rg-canvas"
    ).focus()  # may scroll the canvas into view (smoothly); the arrow keys must not
    _scroll_settled(page)
    scroll = page.evaluate("[scrollX, scrollY]")
    start = rg.view(page)
    page.keyboard.press("ArrowRight")
    _near(rg.view(page)["x"], start["x"] - 60, 0.01)
    page.keyboard.press("ArrowDown")
    _near(rg.view(page)["y"], start["y"] - 60, 0.01)
    page.keyboard.press("Shift+ArrowLeft")
    _near(rg.view(page)["x"], start["x"] - 60 + 300, 0.01)
    page.keyboard.press("ArrowUp")
    _near(rg.view(page)["y"], start["y"], 0.01)
    assert page.evaluate("[scrollX, scrollY]") == scroll
    assert _k(page) == 1


def test_focusing_a_node_by_keyboard_pans_it_into_view(editor):
    page, _ = editor
    rg.bare_canvas(
        page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("far", "number", 1700, 1100)]
    )
    page.locator("#rg-node-b").focus()
    scroll = page.evaluate("[scrollX, scrollY]")
    assert not page.locator("#rg-node-far").evaluate(
        "(e) => { const r = e.getBoundingClientRect(), c = document.getElementById('rg-canvas').getBoundingClientRect();"
        " return r.right < c.right && r.bottom < c.bottom; }"
    )
    page.keyboard.press("Tab")  # the next node in the tab order
    # The browser scrolls the page smoothly after the focus: wait until it is over.
    _scroll_settled(page)
    assert page.evaluate("document.activeElement.id") == "rg-node-far"
    box = _box(page)
    n = page.locator("#rg-node-far").bounding_box()
    assert box["x"] <= n["x"] and n["x"] + n["width"] <= box["x"] + box["width"]
    assert box["y"] <= n["y"] and n["y"] + n["height"] <= box["y"] + box["height"]
    # Neither the page nor the canvas scrolled: the view panned instead.
    assert page.evaluate("[scrollX, scrollY]") == scroll
    assert (
        page.evaluate(
            "(() => { const c = document.getElementById('rg-canvas'); return c.scrollLeft + c.scrollTop; })()"
        )
        == 0
    )


def test_the_page_follows_a_focused_node_only_as_far_as_the_node_needs(editor):
    page, _ = editor
    rg.bare_canvas(
        page, [("a", "number", 20, 40), ("b", "round", 330, 40), ("far", "number", 1700, 1100)]
    )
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


def test_a_selected_problem_pans_to_a_node_that_is_out_of_view(editor):
    page, _ = editor
    rg.bare_canvas(page, [("far", "number", 1700, 1100)])
    page.evaluate("RuleGraph.update((g) => { g.nodes.find((n) => n.id === 'far').settings = {}; })")
    page.get_by_role("list", name="Problems").get_by_role("button", name="needs a number").click()
    box = _box(page)
    n = page.locator("#rg-node-far").bounding_box()
    assert box["x"] <= n["x"] and n["x"] + n["width"] <= box["x"] + box["width"]
    assert box["y"] <= n["y"] and n["y"] + n["height"] <= box["y"] + box["height"]


def test_two_fingers_pan_and_pinch_and_one_finger_is_left_to_the_page(editor):
    page, _ = editor
    _three(page)
    assert page.locator("#rg-canvas").evaluate("(c) => getComputedStyle(c).touchAction") == "pan-y"
    box = _box(page)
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
    _near(result["k"], 2, 0.01)
    # The point between the fingers stayed between them.
    _near(result["moved"]["x"], result["under"]["x"], 0.5)
    _near(result["moved"]["y"], result["under"]["y"], 0.5)


# ---- zoom-aware pointer work ---------------------------------------------------------------------


def test_dragging_a_wire_and_a_node_work_at_50_percent(editor):
    page, _ = editor
    head_a, _, _ = _three(page)
    page.evaluate("RuleGraph.view.set(0, 0, 0.5)")
    rg.drag(page, rg.port(page, "a", "value"), rg.port(page, "b", "in"))
    page.wait_for_function("RuleGraph.state.graph.links.length === 1")
    box = head_a.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 50, box["y"] + 25, steps=4)
    page.mouse.move(
        box["x"] + 80, box["y"] + 45, steps=4
    )  # 60 and 40 screen px: 120 and 80 graph px
    page.mouse.up()
    page.wait_for_function("RuleGraph.state.graph.nodes.find((n) => n.id === 'a').pos.x > 100")
    assert _positions(page)["a"] == (140, 120)
    # The wire still ends on the ports of the moved node.
    link = page.locator(".rg-link-line").first
    end = link.evaluate(
        "(p) => { const pt = p.getPointAtLength(0).matrixTransform(p.getScreenCTM()); return [pt.x, pt.y]; }"
    )
    dot = rg.port(page, "a", "value").bounding_box()
    _near(end[0], dot["x"] + dot["width"] / 2, 2)
    _near(end[1], dot["y"] + dot["height"] / 2, 2)


# ---- selection, multi-move and undo ---------------------------------------------------------------


def _select_a_and_b(page, head_a, head_b):
    head_a.click()
    head_b.click(modifiers=["Shift"])
    assert _ids(page) == ["a", "b"]


def test_dragging_one_of_two_selected_nodes_moves_both_and_one_undo_restores_both(editor):
    page, _ = editor
    head_a, head_b, _ = _three(page)
    page.evaluate("RuleGraph.view.set(0, 0, 0.5)")
    before = _positions(page)
    _select_a_and_b(page, head_a, head_b)
    box = head_a.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 50, box["y"] + 25, steps=4)
    page.mouse.move(
        box["x"] + 70, box["y"] + 35, steps=4
    )  # 50 and 30 screen px: 100 and 60 graph px
    page.mouse.up()
    after = _positions(page)
    assert after["a"] == (before["a"][0] + 100, before["a"][1] + 60)
    assert after["b"] == (before["b"][0] + 100, before["b"][1] + 60)
    assert after["c"] == before["c"] and after["final"] == before["final"]
    assert _ids(page) == ["a", "b"]
    page.keyboard.press("Control+z")
    assert _positions(page) == before
    expect(page.locator("#rg-hint")).to_have_text("Undid the move.")
    page.keyboard.press("Control+z")
    expect(page.locator("#rg-hint")).to_have_text("Nothing to undo.")
    assert _positions(page) == before


def test_a_node_outside_the_selection_moves_alone(editor):
    page, _ = editor
    head_a, head_b, head_c = _three(page)
    _select_a_and_b(page, head_a, head_b)
    before = _positions(page)
    box = head_c.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(box["x"] + 50, box["y"] + 5, steps=4)
    page.mouse.up()
    after = _positions(page)
    assert after["c"][0] > before["c"][0]
    assert after["a"] == before["a"] and after["b"] == before["b"]


def test_shift_drag_on_empty_space_selects_the_nodes_it_touches(editor):
    page, _ = editor
    _three(page)
    box = _box(page)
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
    assert _ids(page) == ["a", "b"]
    expect(page.locator(".rg-node.is-selected")).to_have_count(2)
    expect(page.locator("#rg-hint")).to_have_text("Selected 2 items.")
    # Another band adds to the selection.
    page.keyboard.down("Shift")
    page.mouse.move(box["x"] + 5, box["y"] + 300)
    page.mouse.down()
    page.mouse.move(box["x"] + 120, box["y"] + 380, steps=4)
    page.mouse.up()
    page.keyboard.up("Shift")
    assert sorted(_ids(page)) == ["a", "b", "c"]
    # Nothing moved, panned or opened.
    assert _positions(page)["a"] == (20, 40)
    assert rg.view(page) == {"x": 0, "y": 0, "k": 1}
    expect(page.locator("#rg-dialog")).to_be_hidden()


def test_a_plain_drag_on_empty_space_pans_and_does_not_select(editor):
    page, _ = editor
    _three(page)
    box = _box(page)
    x0, y0 = box["x"] + box["width"] - 100, box["y"] + 100
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x0 - 90, y0 + 40, steps=4)
    page.mouse.up()
    _near(rg.view(page)["x"], -90, 0.5)
    _near(rg.view(page)["y"], 40, 0.5)
    assert _ids(page) == []


def test_the_arrow_keys_move_every_selected_node_in_one_undo_step(editor):
    page, _ = editor
    head_a, head_b, _ = _three(page)
    before = _positions(page)
    graph_before = rg.stripped(rg.graph(page))
    _select_a_and_b(page, head_a, head_b)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Shift+ArrowDown")
    after = _positions(page)
    for node in "ab":
        assert after[node] == (before[node][0] + 20, before[node][1] + 50)
    assert after["c"] == before["c"]
    # Only `pos` changed: the server sees nothing to save.
    assert rg.stripped(rg.graph(page)) == graph_before
    page.keyboard.press("Control+z")
    assert _positions(page) == before
    page.keyboard.press("Control+z")
    expect(page.locator("#rg-hint")).to_have_text("Nothing to undo.")


def test_arrow_keys_never_push_a_node_out_of_the_graphs_corner(editor):
    page, _ = editor
    head_a, _, _ = _three(page)
    head_a.click()
    for _i in range(3):
        page.keyboard.press("Shift+ArrowLeft")
    assert _positions(page)["a"][0] == 0


def test_shift_space_adds_the_focused_node_to_the_selection_and_plain_space_does_not(
    editor,
):
    page, _ = editor
    _three(page)
    page.locator("#rg-node-a").focus()  # a focused node is selected, alone
    assert _ids(page) == ["a"]
    page.keyboard.press(" ")  # plain Space on a node does nothing
    page.keyboard.press("Tab")
    assert _ids(page) == ["b"]
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Space")  # starts adding: a stays selected
    assert _ids(page) == ["a"]
    page.keyboard.press("Tab")  # b is focused, the selection is kept
    assert _ids(page) == ["a"]
    page.keyboard.press("Shift+Space")
    assert _ids(page) == ["a", "b"]
    page.keyboard.press("Tab")
    page.keyboard.press("Control+Space")  # Ctrl+Space is not a selection key (macOS keeps it)
    assert _ids(page) == ["a", "b"]
    page.keyboard.press("Shift+Space")
    assert _ids(page) == ["a", "b", "c"]
    page.keyboard.press("Shift+Space")  # takes it out again ...
    assert _ids(page) == ["a", "b"]
    assert page.evaluate("document.activeElement.id") == "rg-node-c"  # ... and focus stays on c
    expect(page.locator("#rg-node-a")).to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-node-b")).to_have_attribute("aria-current", "true")
    page.locator("#rg-node-c .rg-node-head").click()  # a click ends adding: c alone
    assert _ids(page) == ["c"]


def test_adding_ends_when_focus_leaves_the_canvas_and_ctrl_d_copies_what_is_selected(editor):
    page, _ = editor
    _three(page)
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Shift+Space")
    page.keyboard.press("Tab")  # Tab between nodes keeps adding
    page.keyboard.press("Shift+Space")
    assert _ids(page) == ["a", "b"]
    page.keyboard.press("Control+d")  # the selection the user sees: both copied
    assert len(rg.graph(page)["nodes"]) == 3 + 1 + 2  # three, the Final score, two copies
    page.keyboard.press("Control+z")
    page.locator("#rg-node-a").focus()
    page.keyboard.press("Shift+Space")
    page.get_by_role("button", name="Fit", exact=True).focus()  # focus leaves the canvas
    page.locator("#rg-node-b").focus()
    assert _ids(page) == ["b"]  # focusing b selects it alone again
    page.keyboard.press("Control+d")
    assert len(rg.graph(page)["nodes"]) == 3 + 1 + 1


# ---- duplicate -------------------------------------------------------------------------------------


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
    _link(page, LINK, {**LINK, "id": "l2", "from": {"node": "x", "port": "value"}})
    return [page.locator(f"#rg-node-{i} .rg-node-head") for i in "abx"]


def test_ctrl_d_duplicates_the_selection_with_settings_and_inner_links(editor):
    page, _ = editor
    head_a, head_b, _ = _wired(page)
    before = rg.graph(page)
    page.evaluate(
        "document.addEventListener('keydown', (e) => { window.__prevented = e.defaultPrevented; })"
    )
    _select_a_and_b(page, head_a, head_b)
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
    assert _ids(page) == [copy_a["id"], copy_b["id"]]
    expect(page.locator(f'[id="rg-node-{copy_a["id"]}"]')).to_have_attribute("aria-current", "true")
    expect(page.locator("#rg-hint")).to_have_text("Duplicated 2 nodes.")
    # One undo takes the copies and their link away; the selection forgets them.
    page.keyboard.press("Control+z")
    assert rg.graph(page) == before
    assert _ids(page) == []
    expect(page.locator("#rg-hint")).to_have_text("Undid the duplicate.")


def test_the_duplicate_button_follows_the_selection(editor):
    page, _ = editor
    head_a, _, _ = _wired(page)
    button = page.get_by_role("button", name="Duplicate", exact=True)
    expect(button).to_be_disabled()
    head_a.click()
    expect(button).to_be_enabled()
    button.click()
    expect(page.locator("#rg-hint")).to_have_text("Duplicated Cap.")
    assert len(rg.graph(page)["nodes"]) == 5
    assert len(_ids(page)) == 1 and _ids(page)[0] not in ("a", "b", "x")
    page.locator("#rg-canvas").click(position={"x": 5, "y": 5})
    expect(button).to_be_disabled()


def test_the_final_score_cannot_be_duplicated(editor):
    page, _ = editor
    head_a, _, _ = _wired(page)
    final = page.locator("#rg-node-final .rg-node-head")
    final.click()
    page.keyboard.press("Control+d")
    expect(page.locator("#rg-hint")).to_have_text("The final score node cannot be duplicated")
    assert len(rg.graph(page)["nodes"]) == 4
    # Among others, only they are copied.
    head_a.click()
    final.click(modifiers=["Shift"])
    page.keyboard.press("Control+d")
    expect(page.locator("#rg-hint")).to_contain_text("The final score node cannot be duplicated")
    nodes = rg.graph(page)["nodes"]
    assert len(nodes) == 5
    assert [n["type"] for n in nodes].count("final") == 1


def test_a_copy_loses_the_input_bind_and_gets_the_no_binds_note(editor):
    page, _ = editor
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
    assert (
        next(n for n in nodes if n["id"] == "a")["binds"] == "line.lops_evac"
    )  # the original keeps it
    notes = [p for p in answer.value.json()["problems"] if p["code"] == "no-binds"]
    assert [p["nodes"] for p in notes] == [[copy["id"]]]
    assert "is not linked to a field of the judge screen" in notes[0]["message"]


# ---- palette -----------------------------------------------------------------------------------------


def _centre_of(page, node_id):
    return rg.centre(page.locator(f'[id="rg-node-{node_id}"]'))


def test_a_palette_click_adds_the_node_at_the_middle_of_the_view(editor):
    page, _ = editor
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
    _near(nx, cx, 12)
    _near(ny, cy, 12)
    assert _ids(page) == [node["id"]]
    expect(page.locator(f'[id="rg-node-{node["id"]}"]')).to_be_focused()
    # After a pan and a zoom, the next click follows the view; it takes a free spot beside the first.
    x, y = rg.canvas_centre(page)
    _wheel(page, x + 150, y + 90, -400)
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


def test_a_palette_button_dropped_on_the_canvas_lands_on_the_drop_point(editor):
    page, _ = editor
    rg.bare_canvas(page, [("a", "number", 20, 40)])
    assert rg.palette_row(page, "Round").get_attribute("draggable") == "true"
    rg.palette_row(page, "Round").drag_to(
        page.locator("#rg-canvas"),
        target_position={"x": 700, "y": 400},  # clear of the open menu
    )
    node = rg.graph(page)["nodes"][-1]
    assert node["type"] == "round"
    box = _box(page)
    nx, ny = _centre_of(page, node["id"])
    _near(nx, box["x"] + 700, 12)
    _near(ny, box["y"] + 400, 12)
    assert _ids(page) == [node["id"]]
    # At 50% the drop point is still where the node's middle lands.
    page.evaluate("RuleGraph.view.set(-100, -50, 0.5)")
    rg.palette_row(page, "Number").drag_to(
        page.locator("#rg-canvas"), target_position={"x": 600, "y": 250}
    )
    last = rg.graph(page)["nodes"][-1]
    assert last["type"] == "number"
    nx, ny = _centre_of(page, last["id"])
    _near(nx, box["x"] + 600, 8)
    _near(ny, box["y"] + 250, 8)
    _near(last["pos"]["x"] + 100, (600 + 100) / 0.5, 2)


def test_question_ports_fold_behind_a_row_and_long_labels_are_cut(editor):
    """JS only: the fold row, its keyboard path, label truncation and no cardinality marks. A scoring
    node is injected into the Rescue editor (its check complains about the scope; the drawing does not care)."""
    page, _ = editor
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
    expect(node.locator(".rg-card")).to_have_text(["", "", ""])  # outputs carry no mark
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


def test_a_group_menu_adds_a_node_by_keyboard_and_tidy_up_lays_a_reversed_chain_out_left_to_right(
    editor,
):
    """JS only: the menu's keyboard path (open, move, add, focus on the new node) and Tidy up."""
    page, _ = editor
    rg.bare_canvas(page, [("a", "number", 600, 40), ("b", "round", 20, 40)])
    final = next(n["id"] for n in rg.graph(page)["nodes"] if n["type"] == "final")
    page.evaluate(
        """(final) => RuleGraph.update((g) => g.links.push(
            {id: "l1", type: "number", from: {node: "a", port: "value"}, to: {node: "b", port: "in"}},
            {id: "l2", type: "number", from: {node: "b", port: "out"}, to: {node: final, port: "score"}}))""",
        final,
    )
    group = page.locator("[data-rg-palette]").get_by_role("button", name="Numbers", exact=True)
    group.focus()
    page.keyboard.press("ArrowDown")
    expect(group).to_have_attribute("aria-expanded", "true")
    rows = page.locator(f"#{group.get_attribute('aria-controls')} .rg-chip")
    expect(rows.first).to_be_focused()
    page.keyboard.press("ArrowDown")
    wanted = rows.nth(1).get_attribute("data-type")
    page.keyboard.press("Enter")
    added = rg.graph(page)["nodes"][-1]
    assert added["type"] == wanted
    expect(page.locator(rg.node(added["id"]))).to_be_focused()
    expect(group).to_have_attribute("aria-expanded", "false")
    group.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Escape")
    expect(group).to_be_focused()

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
