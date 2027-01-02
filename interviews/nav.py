"""Names the Interviews page shares: its saved-filter list keys and tab bar. Its sports are the
inspection hub's (``inspection.nav.HUB_SPORTS``): soccer and rescue.
"""

from django.utils.translation import gettext_lazy as _

# core.web.saved_filters list keys of the tabs with a league filter (one filter per sport each).
ASSIGNMENTS_LIST = "interviews_assignments"
STATUS_LIST = "interviews_status"
TEMPLATES_LIST = "interviews_templates"

# The tab bar of the Interviews page: (key, label, view name), in the order of the Documents
# tabs (Interviews = Documents, Interviewers = Reviewers, Schedule = Answers). A tab is one view
# of the page, so the topbar trail ends at Interviews on every one.
INTERVIEW_TABS = (
    ("interviews", _("Interviews"), "interviews:hub"),
    ("status", _("Status"), "interviews:status"),
    ("assignments", _("Interviewers"), "interviews:assignments"),
    ("schedule", _("Schedule"), "interviews:schedule"),
    ("templates", _("Templates"), "interviews:templates"),
)
INTERVIEW_TAB_VIEWS = frozenset(name for _, _, name in INTERVIEW_TABS)

# The view names of the organizer pages: the Interviews tool of a sport owns them (the
# interviewer's pages, My interviews and the score form, belong to My interviews).
ORGANIZER_PREFIXES = (
    "interviews:hub",
    "interviews:status",
    "interviews:assignments",
    "interviews:schedule",
    "interviews:template",
    "interviews:interview_",
    "interviews:team",
    "interviews:score_reopen",
    "interviews:conflict_clear",
)
