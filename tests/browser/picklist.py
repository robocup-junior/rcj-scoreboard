"""Pick a row of a pick list (``core.web.widgets.PickList``) in a browser test.

Works on a list that is always open and on one closed into a field or a popover: when the row is
not visible, the list's toggle button (``[data-pl-pop-btn]`` of its ``[data-pl-popover]``) is
clicked first.
"""

import re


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
    if not box.is_visible():
        plist.locator("xpath=ancestor::*[@data-pl-popover][1]").locator("[data-pl-pop-btn]").click()
    # A click, not check(): a list that submits on change may re-render the radio unticked (a
    # page that asks first) and hidden, and check() would retry its "is it ticked now" until timeout.
    if box.get_attribute("type") == "radio":
        if not box.is_checked():
            box.click()
    else:
        box.check()
