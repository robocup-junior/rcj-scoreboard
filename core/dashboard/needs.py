""" "Needs you": the few most urgent needed to-dos the viewer can act on. It reads the unfiltered
to-dos, so the filter of the full list below never changes it."""

from core.people.todo import is_volunteer_item
from core.setup.todo import build_panel

#: How many to-dos the box names; the rest are in the full list.
LIMIT = 3


def needs_you(
    items, *, staff, now, started, read_only: bool, wizard_line: bool, said_above: tuple
) -> dict:
    """``items`` are every to-do of the tournament. A to-do the box already says in a line of its
    own is not named twice: an open setup step, and the volunteer categories in ``said_above``
    (``core.people.todo.CATEGORIES``). An archived tournament needs nothing."""
    panel = build_panel(items, staff=staff, now=now, started=started)
    if read_only:
        return {"rows": [], "needed": 0, "open": panel.open_count}
    skip = tuple(f"volunteers:{category}:" for category in said_above)
    if wizard_line:
        skip += ("wizard:",)
    rows = [
        row
        for _urgency, _label, rows in panel.groups
        for row in rows
        if row.item.required and row.actionable and not row.item.key.startswith(skip)
    ]
    # Within one urgency: running matches, then soonest first; volunteer items without a date stay
    # after dated ones.
    rows.sort(
        key=lambda row: (
            row.item.urgency(now),
            not row.item.match_running,
            row.item.due is None,
            row.item.due.timestamp() if row.item.due else 0,
            is_volunteer_item(row.item),
        )
    )
    return {
        "rows": rows[:LIMIT],
        "needed": panel.needed_count,
        "open": panel.open_count,
    }
