"""Names the Documents area shares: its saved-filter list keys and its tab bar."""

# core.saved_filters list keys of the Documents tabs (one filter per sport each).
STATUS_LIST = "documents_status"
STATUS_REVIEWERS_LIST = "documents_status_reviewers"
REVIEWERS_LIST = "documents_reviewers"
RANKING_LIST = "documents_ranking"
ANSWERS_LIST = "documents_answers"
# The Templates tab (one filter for the tournament's templates and the library under them) and
# the site library (no tournament).
TYPES_LIST = "documents_types"
SITE_TYPES_LIST = "documents_site_types"

# The tab bar of the Documents area: (key, label, view name), in tab order. A tab is one view of
# the Documents page, not a page below it, so the topbar trail ends at Documents on every one.
DOCUMENTS_TABS = (
    ("items", "Documents", "documents:hub"),
    ("submissions", "Status", "documents:submissions"),
    ("reviewers", "Reviewers", "documents:reviewers"),
    ("ranking", "Ranking", "documents:ranking"),
    ("answers", "Answers", "documents:answers"),
    ("types", "Templates", "documents:tournament_types"),
)
DOCUMENTS_TAB_VIEWS = frozenset(name for _, _, name in DOCUMENTS_TABS)
