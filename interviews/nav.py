"""Names the Interviews page shares: its sports, saved-filter list keys and tab bar."""

from core.models import League

# The sports with interviews. OnStage has no Ranking page to feed.
HUB_SPORTS = (League.Type.SOCCER, League.Type.RESCUE)

# core.saved_filters list keys of the tabs with a league filter (one filter per sport each).
ASSIGNMENTS_LIST = "interviews_assignments"
STATUS_LIST = "interviews_status"
TEMPLATES_LIST = "interviews_templates"

# The tab bar of the Interviews page: (key, label, view name), in tab order. A tab is one view
# of the page, so the topbar trail ends at Interviews on every one.
INTERVIEW_TABS = (
    ("interviews", "Interviews", "interviews:hub"),
    ("assignments", "Interviewers", "interviews:assignments"),
    ("status", "Status", "interviews:status"),
    ("templates", "Templates", "interviews:templates"),
)
INTERVIEW_TAB_VIEWS = frozenset(name for _, _, name in INTERVIEW_TABS)

# The view names of the organizer pages: the Interviews tool of a sport owns them (the
# interviewer's pages, My interviews and the score form, belong to My interviews).
ORGANIZER_PREFIXES = (
    "interviews:hub",
    "interviews:status",
    "interviews:assignments",
    "interviews:template",
    "interviews:interview_",
    "interviews:team",
    "interviews:score_reopen",
    "interviews:conflict_clear",
)
