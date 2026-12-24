"""Pick a row of a pick list (``core.web.widgets.PickList``) in a browser test.

Works on a list that is always open and on one closed into a field or a popover: when the row is
not visible, the list's toggle button (``[data-pl-pop-btn]`` of its ``[data-pl-popover]``) is
clicked first.
"""

import contextlib
import re

from django.conf import settings
from playwright.sync_api import expect

STATIC = settings.BASE_DIR / "static"


def pick(scope, label=None, *, value=None):
    """Tick the row whose label is ``label`` (exact) or whose box has ``value``, in the one pick
    list that ``scope`` is or holds (a locator of the list by its id, or of a field around it)."""
    plist = scope.locator("xpath=descendant-or-self::*[@data-picklist]").first
    if value is not None:
        box = plist.locator(f'[data-pl-row] input[value="{value}"]')
    else:
        text = re.compile(rf"^\s*{re.escape(label)}\s*$")
        rows = plist.locator("[data-pl-row]").filter(has=scope.page.locator("label", has_text=text))
        box = rows.locator('input[type="radio"], input[type="checkbox"]')
    box = box.first
    # Ask the toggle, not the row: a panel just closed by an earlier pick is still visible for a
    # moment, and a click skipped on that sight leaves the row hidden.
    button = plist.locator("xpath=ancestor::*[@data-pl-popover][1]").locator("[data-pl-pop-btn]")
    if button.count() and button.get_attribute("aria-expanded") != "true":
        button.click()
    # A click, not check(): a list that submits on change may re-render the radio unticked (a
    # page that asks first) and hidden, and check() would retry its "is it ticked now" until timeout.
    if box.get_attribute("type") == "radio":
        if not box.is_checked():
            box.click()
            if button.count():
                # picklist.js closes a single list in a timeout after the change: let it close,
                # or the next pick sees the panel still open and then loses it.
                # (a page that re-renders the list open, a swap, never closes: stop waiting)
                with contextlib.suppress(AssertionError):
                    expect(button).to_have_attribute("aria-expanded", "false", timeout=1000)
    else:
        box.check()


def mount(page, form):
    """The widget markup in a bare page with the shipped CSS and script; submits are recorded."""
    page.set_content(f"<!doctype html><html><body>{form}<p>Outside</p></body></html>")
    page.add_style_tag(path=STATIC / "vendor" / "bootstrap" / "bootstrap.min.css")
    page.add_style_tag(path=STATIC / "css" / "rcj-components.css")
    page.evaluate(
        "window.submits = []; document.addEventListener('submit', (e) => { e.preventDefault();"
        " window.submits.push(new URLSearchParams(new FormData(e.target)).toString()); });"
    )
    page.add_script_tag(path=STATIC / "js" / "i18n.js")
    page.add_script_tag(path=STATIC / "js" / "picklist.js")
