"""Names the inspection hub shares: its saved-filter list keys and its tab bar."""

# core.saved_filters list key of the Checklists tab (one filter per sport).
CHECKLISTS_LIST = "inspection_checklists"

# The tab bar of the hub: (key, label, view name), in tab order. A sport adds tabs of its own
# (``inspection.sports.ExtraTab``, soccer: Modules) after these. A tab is one view of the Inspection
# page, so the topbar trail ends at Inspection on every one.
INSPECTION_TABS = (
    ("inspections", "Inspections", "inspection:hub"),
    ("checklists", "Checklists", "inspection:checklists"),
    ("setup", "Setup", "inspection:setup"),
)
INSPECTION_TAB_VIEWS = frozenset(name for _, _, name in INSPECTION_TABS)
