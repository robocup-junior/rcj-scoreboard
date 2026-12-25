"""Names the People area shares: the saved-filter list key and the tab bar of its Volunteer
applications page."""

# core.web.saved_filters list key of the Volunteer applications page: one filter for all its list
# tabs, so the tab, never a saved filter, chooses the status.
APPLICATIONS_LIST = "applications"

# The tab bar of Volunteer applications: (key, label, view name), in tab order. Each tab is its
# own URL. Drafts shows to those who manage volunteers, Held in international mode, Form and
# Settings to organizers (``core.views.applications.application_tabs``).
APPLICATION_TABS = (
    ("drafts", "Drafts", "tournament:applications_drafts"),
    ("waiting", "Waiting", "tournament:applications"),
    ("held", "Held", "tournament:applications_held"),
    ("waitlist", "Waiting list", "tournament:applications_waitlist"),
    ("approved", "Accepted", "tournament:applications_approved"),
    ("declined", "Declined", "tournament:applications_declined"),
    ("form", "Form", "tournament:applications_form"),
    ("settings", "Settings", "tournament:applications_settings"),
)
