"""Helpers of the judge screen designer's browser tests: the tile on show, the preview's arrangement, the limits the designer
computes, and the pointer."""

from playwright.sync_api import expect

# The tiles a test grabs: locked ones that always exist on the Scoring page.
CLOCK = "f:sc_clock"
MAP = "f:sc_map"


def tile(page, ref):
    return page.locator(f'#jd-preview .jd-ot[data-ref="{ref}"]')


def arrangement(page):
    """What the preview draws: {ref: (x, y, w, h)} of the page and device on show."""
    return page.evaluate(
        """() => Object.fromEntries([...document.querySelectorAll('#jd-preview .rj-tile')].map(
            t => [t.dataset.ref, ['x', 'y', 'w', 'h'].map(k => Number(t.dataset[k]))]))"""
    )


def problems(page):
    """Why the draft's arrangements would be refused (an empty list when none): outside the area, outside the limits
    (a group's height measured at its width), or on another tile."""
    found = page.evaluate(
        """() => {
        const D = window.RCJDesigner, S = D.App.state(), info = S.data.bundle.tiles, out = [];
        Object.entries(S.doc.layouts).forEach(([pg, devices]) => Object.entries(devices).forEach(([dev, arr]) => {
          const box = D.Layouts.area(info.grid, pg, dev);
          arr.forEach((t, i) => {
            const lim = D.Layouts.limits(S.doc, info, t.ref, t.w, dev);
            if (t.x < 0 || t.y < 0 || t.x + t.w > box.w || t.y + t.h > box.h) out.push(pg + dev + ' outside ' + t.ref);
            if (t.w < lim.min[0] || t.w > lim.max[0] || t.h < lim.min[1] || t.h > lim.max[1]) out.push(pg + dev + ' limits ' + t.ref);
            arr.slice(i + 1).forEach(o => { if (D.Layouts.overlap(t, o)) out.push(pg + dev + ' overlap ' + t.ref + ' ' + o.ref); });
          });
        }));
        return out;
      }"""
    )
    return found


def scale(page):
    """How much the preview scales the frame: screen px per reference px."""
    return page.evaluate(
        "() => { const g = document.querySelector('#jd-preview .rj-grid'); return g.getBoundingClientRect().width / g.offsetWidth; }"
    )


def limits(page, ref, width=None):
    """The tile's limits {min: [w, h], max: [w, h]} in px, as the designer computes them (a group's least height at `width`)."""
    return page.evaluate(
        "([ref, w]) => { const D = window.RCJDesigner, S = D.App.state(); return D.Layouts.limits(S.doc, S.data.bundle.tiles, ref, w); }",
        [ref, width],
    )


def settled(page, ref, **want):
    """Waits for the preview to draw `ref` with the given x, y, w, h (a change is drawn on the next frame)."""
    for key, value in want.items():
        expect(page.locator(f'#jd-preview .rj-tile[data-ref="{ref}"]')).to_have_attribute(
            f"data-{key}", str(value)
        )


def box_of(locator):
    """The box of a control the page may be drawing again (the server's preview answer redraws it)."""
    for _ in range(20):
        found = locator.bounding_box()
        if found:
            return found
        locator.page.evaluate(
            "() => new Promise(requestAnimationFrame)"
        )  # a frame, not a fixed wait
    raise AssertionError(f"{locator} is not on screen")


def grab(page, source):
    """Press the mouse on the middle of `source`; returns that point on screen."""
    box = box_of(source)
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    return x, y


def drag(page, source, dx, dy, steps=6, alt=False):
    """Press on `source` and release `dx` px across and `dy` down, in the frame's reference px; Alt held for free placement."""
    k = scale(page)
    x, y = grab(page, source)
    if alt:
        page.keyboard.down("Alt")
    page.mouse.move(x + dx * k, y + dy * k, steps=steps)
    page.mouse.up()
    if alt:
        page.keyboard.up("Alt")


def draft(page, refs):
    """The x, y, w, h of tiles `refs` in the draft's landscape Scoring arrangement (what Save would send)."""
    return page.evaluate(
        """(refs) => Object.fromEntries(RCJDesigner.App.state().doc.layouts.scoring.land
            .filter(t => refs.includes(t.ref)).map(t => [t.ref, [t.x, t.y, t.w, t.h]]))""",
        refs,
    )


def fresh(page):
    """The designer loaded again as it was first opened: unsaved changes and what the browser kept are dropped."""
    if not getattr(page, "_leaves", False):
        page.on("dialog", lambda d: d.accept())  # "leave with unsaved changes?"
        page._leaves = True
    page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
    page.goto(page.url.split("#")[0])
    getattr(page, "pending", set()).clear()  # the left page's requests never report back
    expect(page.locator("#jd-preview .rj-tile").first).to_be_visible()


def stages(page, *steps):
    """Runs each step of a page's one flow test on the designer as first opened."""
    for i, step in enumerate(steps):
        if i:
            fresh(page)
        step(page)
