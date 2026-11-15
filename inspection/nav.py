"""Names the inspection hub shares: its saved-filter list keys, its sports and its tab bar."""

from core.models import League
from core.roles import Cap

# core.saved_filters list keys: the Checklists tab (one filter per sport) and the site library
# (no tournament).
CHECKLISTS_LIST = "inspection_checklists"
SITE_CHECKLISTS_LIST = "inspection_site_checklists"

# The Inspections tab's filter (one per sport).
INSPECTIONS_LIST = "inspection_inspections"

# The sports the hub offers. OnStage has no robots to inspect.
HUB_SPORTS = (League.Type.SOCCER, League.Type.RESCUE)

# Who may open the hub's first tab: those who configure inspections and those who inspect
# robots (in any hub sport).
HUB_CAPS = (Cap.LEAGUE_CONFIGURE, Cap.INSPECTION_RECORD)

# The tab bar of the hub: (key, label, view name), in tab order. A sport adds tabs of its own
# (``inspection.sports.ExtraTab``, soccer: Modules) after these. A tab is one view of the Inspection
# page, so the topbar trail ends at Inspection on every one. Only the first is for inspectors;
# the others need ``league.configure``.
INSPECTION_TABS = (
    ("inspections", "Inspections", "inspection:hub"),
    ("checklists", "Checklists", "inspection:checklists"),
    ("setup", "Setup", "inspection:setup"),
)
INSPECTION_TAB_VIEWS = frozenset(name for _, _, name in INSPECTION_TABS)


def sports_holding(staff, caps, sports=HUB_SPORTS) -> list[str]:
    """The ``sports`` (the hub's by default) in which ``staff`` holds any of ``caps``; every one
    for hosts and site admins."""
    return [
        sport
        for sport in sports
        if staff.everything or any(cap in staff.caps(None, sport) for cap in caps)
    ]


def team_url(slug: str, team, robot: int | None = None, **query) -> str:
    """The team inspection page of ``team`` (``/t/<slug>/inspection/teams/<pk>/``); ``robot``
    narrows it to one robot, ``query`` adds more (``new=1``, ``occasion=...``)."""
    from urllib.parse import urlencode

    from django.urls import reverse

    params = {**({"robot": robot} if robot is not None else {}), **query}
    url = reverse("inspection:team", kwargs={"slug": slug, "team_pk": team.pk})
    return f"{url}?{urlencode(params)}" if params else url
