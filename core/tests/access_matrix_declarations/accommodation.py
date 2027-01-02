"""The access matrix part for accommodation: the overview and one request's pages, for the
organizers and the LOC, the organizers' Blocks tab, a volunteer's own form and the proof files (their owners are in test_accommodation.py)."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import (
    CapabilityRule,
    Outcome,
    Rule,
    holds,
    loc_member,
)

CAPABILITIES = {
    "tournament:accommodation_blocks": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
}

_CONFIRMERS = Rule(
    lambda c, w: (
        holds(c, Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None)
        or (w.tournament.accommodation_enabled and loc_member(c, w))
    ),
    "those who manage all volunteers, and the LOC of an international tournament that offers beds",
)

EXCEPTIONS = {
    "tournament:accommodation": _CONFIRMERS,
    "tournament:accommodation_confirm": _CONFIRMERS,
    "tournament:accommodation_decline": _CONFIRMERS,
    "tournament:volunteer_accommodation": Rule(
        lambda c, w: c.sees(w.tournament.is_public),
        "whoever can see the tournament: the caller's own request, if they may ask; opened, "
        "it leads to the section of the volunteer page (a private "
        "tournament is a 404 for the rest; test_accommodation.py)",
        denied=Outcome.NOT_FOUND,
    ),
    "tournament:accommodation_file": Rule(
        lambda c, w: False,
        "the file's volunteer and the bed confirmers only, a 404 for everyone else; the world's "
        "file is no proof of travel (test_accommodation.py has the owners)",
        denied=Outcome.NOT_FOUND,
        get_only=True,
    ),
}
