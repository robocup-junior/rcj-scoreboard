"""Opens the saved pages in a browser, finds the tagged texts and takes the pictures."""

import io
import json
import re
from collections import Counter
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import quote

from django.contrib.staticfiles import finders
from marking import BITS, END, START, tagged
from PIL import Image

WIDTH = 1100
TALLEST = 16_000  # WebP holds no more, so a taller page gets several pictures
PLACES = 3  # so many pictures of a text are enough to judge it
ADDRESS = "http://translation.page"

# Where every tagged text is: [number, how, x, y, width, height]. "how" names the attribute that
# holds a text nobody sees on the page, "" for a visible one. A text can span several elements.
_FIND = """([start, end, zero]) => {
  const found = [], open = [];
  const seen = (node) => {
    const parent = node.nodeType === 1 ? node : node.parentElement;
    const element = parent.closest("select") || parent;
    return element.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  };
  const add = (number, box, how = "") => {
    if (box.width > 3 && box.height > 3 && box.right > 0 && box.bottom + scrollY > 0)
      found.push([number, how, box.x + scrollX, box.y + scrollY, box.width, box.height]);
  };
  const tags = new RegExp(start + "([^" + start + "]+)" + start + "|" + end, "g");
  const number = (bits) => parseInt([...bits].map((bit) => (bit === zero ? 0 : 1)).join(""), 2);
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node; (node = walk.nextNode()); ) {
    if (/^(SCRIPT|STYLE|TEMPLATE|NOSCRIPT)$/.test(node.parentElement.tagName)) continue;
    for (const tag of node.data.matchAll(tags)) {
      if (tag[1]) {
        open.push([number(tag[1]), node, tag.index + tag[0].length]);
      } else if (open.length) {
        const [which, from, offset] = open.pop();
        if (!seen(from)) continue;
        const range = document.createRange();
        range.setStart(from, offset);
        range.setEnd(node, tag.index);
        const option = from.parentElement.closest("option");
        add(which, (option ? option.closest("select") : range).getBoundingClientRect());
      }
    }
  }
  // Hints in fields, labels on buttons, and what screen readers and the mouse pointer get.
  for (const name of ["placeholder", "value", "aria-label", "title", "alt"]) {
    for (const element of document.querySelectorAll(`body [${name}]`)) {
      if (!seen(element) || (name === "placeholder" && element.value)) continue;
      for (const tag of element.getAttribute(name).matchAll(tags))
        if (tag[1]) add(number(tag[1]), element.getBoundingClientRect(), /^(placeholder|value)$/.test(name) ? "" : name);
    }
  }
  return found;
}"""


def _states(tab, lists):
    """Opens what is closed, step by step; the caller looks at the page after each."""
    yield
    tab.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    yield
    if lists:
        # A click must not scroll: the top bar would then cover the middle of the picture.
        height = tab.evaluate("document.documentElement.scrollHeight")
        tab.set_viewport_size({**tab.viewport_size, "height": height})
        for button in tab.locator("[data-pl-pop-btn]:visible:enabled").all():
            button.click()
            yield
            tab.keyboard.press("Escape")


def _parts(found):
    """What ``_FIND`` found, by the picture that shows it: ``{top: {number: [[x, y, w, h, how],
    ...]}}``. A page higher than one picture gets several, and none cuts a text in two."""
    parts, top = {}, 0
    for number, how, x, y, width, height in sorted(found, key=lambda text: text[3]):
        if y + height > top + TALLEST:
            top = int(y)
        box = [*(round(side) for side in (x, y - top, width, height)), how]
        parts.setdefault(top, {}).setdefault(number, []).append(box)
    return parts


def _picture(tab, top):
    """The page from ``top`` on, at most ``TALLEST`` high."""
    width, height = tab.evaluate(
        "[document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
    )
    clip = {"x": 0, "y": top, "width": width, "height": min(TALLEST, max(1, height - top))}
    return Image.open(io.BytesIO(tab.screenshot(full_page=True, clip=clip))).convert("RGB")


def _tagging_script(keys):
    """Stands in for ``static/js/i18n.js``: the same functions, with tagged results."""
    script = {}
    for number, (domain, context, english) in enumerate(keys):
        if domain == "djangojs":
            script[f"{context or ''}|{english}"] = tagged("|", number).split("|")
    plain = finders.find("js/i18n.js")
    return (
        Path(plain).read_text(encoding="utf-8")
        + f"""
(function () {{
  const tags = {json.dumps(script)};
  const tag = (context, english, text) => {{
    const around = tags[context + "|" + english];
    return around ? around[0] + text + around[1] : text;
  }};
  gettext = (text) => tag("", text, text);
  pgettext = (context, text) => tag(context, text, text);
  ngettext = (one, many, count) => tag("", one, count === 1 ? one : many);
  npgettext = (context, one, many, count) => tag(context, one, count === 1 ? one : many);
}})();"""
    )


def _answer(route, documents, script):
    path = re.sub(r"[?#].*", "", route.request.url.removeprefix(ADDRESS))
    if path in documents:
        return route.fulfill(content_type="text/html; charset=utf-8", body=documents[path])
    if path == "/static/js/i18n.js":
        return route.fulfill(content_type="text/javascript; charset=utf-8", body=script)
    found = path.startswith("/static/") and finders.find(path.removeprefix("/static/"))
    if not found:
        return route.abort()
    return route.fulfill(path=found, content_type=guess_type(found)[0] or "text/plain")


def _fewest(pages, seen=frozenset()):
    """The fewest pages (roughly) that together hold every text at ``PLACES`` places, or at all
    it has when those are fewer. ``seen`` counts as shown already."""
    missing = set().union(*(page["shows"] for page in pages)) - seen
    shown = Counter(text for _, text in seen)

    def gain(page):
        return {place for place in missing & page["shows"] if shown[place[1]] < PLACES}

    chosen = []
    while missing:
        best = max(pages, key=lambda page: len(gain(page)))
        gained = gain(best)
        if not gained:
            break
        missing -= gained
        shown.update(text for _, text in gained)
        chosen.append(best)
    return chosen


def _to_open(pages, seen):
    """The pages to open, while ``seen`` fills with the pictures. A page can hold a text without
    showing it, so each text not seen yet gets a second page."""
    left = pages
    for _ in range(2):
        chosen = _fewest(left, set().union(*(picture["shows"] for picture in seen)))
        yield from chosen
        opened = {id(page) for page in chosen}
        left = [page for page in left if id(page) not in opened]


def take(folder: Path, keys):
    """The pictures that show each text at up to ``PLACES`` places (more where they are at hand), as
    ``[{"name", "w", "h", "image", "boxes": {number: [[x, y, w, h, how], ...]}}]``, each place once per
    text. Also ``{number: name}`` of a page for the texts that are on a page but not seen."""
    from playwright.sync_api import sync_playwright

    pages = [json.loads(file.read_text("utf-8")) for file in sorted(folder.glob("*.json"))]
    for page in pages:
        page["kind"] = json.dumps(page["place"])
        page["shows"] = {(page["kind"], text) for text in page["texts"]}
    script = _tagging_script(keys)
    documents = {}
    seen, listed = [], set()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": WIDTH, "height": 800}, reduced_motion="reduce", locale="en-GB"
        )
        context.route("**/*", lambda route: _answer(route, documents, script))
        # A busy machine takes its time; a page that fails to load is an error.
        context.set_default_timeout(180_000)
        # Scripts add texts too, so the pictures are chosen by what was seen.
        for page in _to_open(pages, seen):
            # Under its own address: scripts read it.
            documents.clear()
            address = quote(page["path"])  # a path may hold a "#"
            documents[address] = page["html"]
            # A tab of its own: a script of the last page may still want to go somewhere.
            tab = context.new_page()
            tab.on("dialog", lambda dialog: dialog.dismiss())
            tab.goto(ADDRESS + address, wait_until="load")
            shown = set()
            # Opening every list takes long: once for each kind of page.
            for _ in _states(tab, lists=page["kind"] not in listed):
                tab.evaluate("scrollTo(0, 0)")  # else the top bar covers the middle
                found = tab.evaluate(_FIND, [START, END, BITS[0]])
                for top, boxes in _parts(found).items():
                    if boxes.keys() <= shown:
                        continue
                    shown |= boxes.keys()
                    image = _picture(tab, top)
                    packed = io.BytesIO()
                    image.save(packed, "WEBP", quality=60, method=4)
                    seen.append(
                        {
                            "kind": page["kind"],
                            "name": page["title"],
                            "w": image.width,
                            "h": image.height,
                            "image": packed.getvalue(),
                            "boxes": boxes,
                            "shows": {(page["kind"], number) for number in boxes},
                        }
                    )
            listed.add(page["kind"])
            tab.close()
        browser.close()
    chosen, had = _fewest(seen), set()
    for picture in chosen:
        new = picture["shows"] - had
        had |= new
        picture["boxes"] = {
            number: boxes
            for number, boxes in picture["boxes"].items()
            if (picture["kind"], number) in new
        }
    visible = {number for _, number in had}
    hidden = {
        number: page["title"] for page in pages for number in page["texts"] if number not in visible
    }
    return chosen, hidden
