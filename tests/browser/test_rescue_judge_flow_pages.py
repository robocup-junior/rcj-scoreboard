"""The judge pages under a flow graph (judge screen v3): what a group is, which blocks a flow hides,
disables or switches, how the stretch moves, and that a reload brings the stretch back. The server's
real bundle is used; a test changes its flows on the way to the browser (the scoring page's HTML is
rewritten), so what is checked is the page's own code, taps, log and reload."""

import json
import re

from playwright.sync_api import expect

from tests.browser.judge_pages import FRESH, maze_world, open_page, score, settled, tile

BUNDLE = re.compile(r'(<script id="judge-bundle" type="application/json">)(.*?)(</script>)', re.S)


def with_flows(page, change):
    """Every scoring page the browser loads gets ``change(bundle)`` applied to its bundle first."""

    def handler(route):
        response = route.fetch()
        body = response.text()
        found = BUNDLE.search(body)
        bundle = json.loads(found.group(2))
        change(bundle)
        text = (
            json.dumps(bundle)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )
        route.fulfill(response=response, body=body[: found.start(2)] + text + body[found.end(2) :])

    page.route(re.compile(r".*/judge/scoring/$"), handler)


def block(bundle, block_id):
    return next(b for b in bundle["screen"]["blocks"] if b["id"] == block_id)


def add_act(bundle, flow, after, **act):
    """An act node in ``flow`` wired from the node ``after``."""
    nodes = bundle["screen"]["flows"][flow]
    node_id = f"x{len(nodes['nodes']) + 1}"
    nodes["nodes"].append({"id": node_id, "type": "act", "x": 0, "y": 0, **act})
    nodes["links"].append({"from": after, "to": node_id})
    return node_id


def stretch_dots(page):
    return page.get_by_role("listitem", name=re.compile("^Stretch "))


def test_a_group_repeats_as_the_run_flow_says(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    found = page.evaluate(
        """() => {
          const b = JSON.parse(document.getElementById('judge-bundle').textContent);
          const F = RCJJudge.Flow;
          return [F.has(b), ...b.screen.groups.map((g) => [g.id, F.repeatOf(b, g)])];
        }"""
    )
    assert found == [True, ["sc_stretch", "stretch"], ["sc_last", "once"]]


def test_a_block_a_flow_starts_hidden_appears_when_the_flow_shows_it(page, judged):
    def change(bundle):
        block(bundle, "in_stretches.lop")["start_hidden"] = True
        add_act(bundle, "sc_stretch", "n3", do="show", tgt="b:in_stretches.lop")

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    expect(page.get_by_text("Lack of progress")).to_have_count(0)
    page.get_by_role("button", name="No, not reached").click()
    expect(page.get_by_text("Lack of progress")).to_be_visible()
    expect(page.locator(".rj-tile-card .rj-stepper .rj-n").first).to_have_text("3")


def test_a_block_a_flow_disables_cannot_be_tapped(page, judged):
    def change(bundle):
        add_act(bundle, "sc_stretch", "n3", do="disable", tgt="b:in_stretches.lop")

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    stepper = page.locator(".rj-tile-card .rj-stepper").first
    expect(stepper.get_by_role("button", name="One more")).to_be_enabled()
    page.get_by_role("button", name="No, not reached").click()
    expect(stepper.get_by_role("button", name="One more")).to_be_disabled()
    expect(stepper.get_by_role("button", name="One less")).to_be_disabled()


def test_yes_advances_the_stretch_tells_it_and_a_reload_keeps_it(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    expect(page.get_by_role("listitem", name=re.compile("Stretch 1.*current"))).to_be_visible()
    page.get_by_role("button", name="Yes, reached").first.click()
    expect(page.get_by_role("listitem", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(page.locator(".rj-strip")).to_contain_text("Stretch 1 closed")
    settled(page)
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))

    page.reload()
    expect(page.get_by_role("listitem", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(page.locator(".rj-strip")).to_have_count(0)  # the strip is for the moment only

    page.get_by_role(
        "button", name=re.compile("^Undo")
    ).click()  # the toolbar's Undo takes the Yes back
    expect(page.get_by_role("listitem", name=re.compile("Stretch 1.*current"))).to_be_visible()


def test_the_stretch_dots_take_no_tap_and_have_no_arrows(page, judged):
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    expect(stretch_dots(page)).to_have_count(3)
    expect(page.locator(".rj-dot").first).not_to_have_attribute("data-a", re.compile("."))
    expect(page.get_by_role("button", name=re.compile("stretch$", re.I))).to_have_count(0)


def test_a_switched_group_says_so_and_back_takes_it_away(page, judged):
    def change(bundle):
        add_act(bundle, "sc_stretch", "n3", do="switch", tgt="g:sc_last", scope="run")

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    expect(page.locator(".rj-switched")).to_have_count(0)
    page.get_by_role("button", name="No, not reached").click()
    banner = page.locator(".rj-switched")
    expect(banner).to_contain_text("Switched the run to Evacuation zone")
    banner.get_by_role("button", name=re.compile("^Back")).click()
    expect(banner).to_have_count(0)
    expect(page.get_by_role("button", name="Yes, reached")).to_be_visible()


def test_a_button_block_scores_nothing_and_sets_a_flow_off(page, judged):
    def change(bundle):
        bundle["screen"]["blocks"].append(
            {"id": "skip", "kind": "button", "label": "Skip the stretch"}
        )
        bundle["screen"]["groups"][0]["members"].append("skip")
        flow = bundle["screen"]["flows"]["sc_stretch"]
        flow["nodes"].append(
            {"id": "b1", "type": "src", "x": 0, "y": 0, "key": "answer", "block": "skip"}
        )
        flow["nodes"].append({"id": "b2", "type": "cond", "x": 0, "y": 0, "op": "is", "val": "yes"})
        flow["nodes"].append(
            {"id": "b3", "type": "act", "x": 0, "y": 0, "do": "advance", "tgt": None}
        )
        flow["links"] += [{"from": "b1", "to": "b2"}, {"from": "b2", "to": "b3"}]

    with_flows(page, change)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    before = settled(page)
    skip = page.get_by_role("button", name="Skip the stretch")
    assert skip.bounding_box()["height"] >= 43.5
    skip.click()
    expect(page.get_by_role("listitem", name=re.compile("Stretch 2.*current"))).to_be_visible()
    expect(score(page)).to_have_text(before)


def test_a_tile_group_shows_its_blocks_on_the_tile_a_flow_names(page, judged):
    maze_world(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    tile(page, "Blue tile").click()
    expect(page.get_by_role("dialog").get_by_text("Blue tile visits").first).to_be_visible()
    page.keyboard.press("Escape")
    tile(page, "PHI victim").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    expect(page.get_by_role("dialog").get_by_text("Blue tile visits")).to_have_count(0)


def test_a_tile_can_be_switched_to_another_group_and_back(page, judged):
    def change(bundle):
        bundle["screen"]["blocks"].append(
            {"id": "swap", "kind": "button", "label": "Count it as a run tile"}
        )
        next(g for g in bundle["screen"]["groups"] if g["id"] == "sc_tile")["members"].append(
            "swap"
        )
        flow = bundle["screen"]["flows"]["sc_tile"]
        flow["nodes"] += [
            {"id": "s1", "type": "src", "x": 0, "y": 0, "key": "answer", "block": "swap"},
            {"id": "s2", "type": "cond", "x": 0, "y": 0, "op": "is", "val": "yes"},
            {
                "id": "s3",
                "type": "act",
                "x": 0,
                "y": 0,
                "do": "switch",
                "tgt": "g:sc_run",
                "scope": "tile",
            },
        ]
        flow["links"] += [{"from": "s1", "to": "s2"}, {"from": "s2", "to": "s3"}]

    with_flows(page, change)
    maze_world(judged)
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    blue = tile(page, "Blue tile")
    blue.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Count it as a run tile").click()
    banner = dialog.locator(".rj-switched")
    expect(banner).to_contain_text("Switched this tile to Run")
    expect(
        dialog.get_by_text("Exit bonus reached")
    ).to_be_visible()  # the Run group's blocks, on this tile
    banner.get_by_role("button", name=re.compile("^Back")).click()
    expect(dialog.locator(".rj-switched")).to_have_count(0)
    expect(dialog.get_by_text("Exit bonus reached")).to_have_count(0)
