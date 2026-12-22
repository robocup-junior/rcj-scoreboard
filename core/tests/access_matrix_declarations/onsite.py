"""The access matrix part for On site (Shape 6): the desk, the tournament's check-in points,
the caterer's counts, and the site's default points."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import G_SITE_ADMIN, CapabilityRule

CAPABILITIES = {
    "tournament:onsite": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
    "tournament:onsite_points": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
    "tournament:onsite_catering": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
}

GLOBAL = {
    "core:checkin_points": G_SITE_ADMIN,
}
