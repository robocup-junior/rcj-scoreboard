"""The access matrix part for Check-in (Shape 6): the list, the no-shows, the tournament's
check-in points, the caterer's counts, and the site's default points."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import G_SITE_ADMIN, Rule, holds, loc_member

_RUNS = Rule(
    lambda c, w: holds(c, Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None) or loc_member(c, w),
    "those who manage all volunteers, and the LOC",
)

EXCEPTIONS = {
    "tournament:onsite": Rule(
        lambda c, w: holds(c, Cap.VOLUNTEERS_MANAGE, None) or loc_member(c, w),
        "the organizers, the LOC and the league committees: any desk checks anyone in",
    ),
    "tournament:onsite_points": _RUNS,
    "tournament:onsite_catering": _RUNS,
    "tournament:onsite_no_shows": _RUNS,
    "tournament:onsite_no_show": _RUNS,
}

GLOBAL = {
    "core:checkin_points": G_SITE_ADMIN,
}
