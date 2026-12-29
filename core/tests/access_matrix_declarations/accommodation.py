"""The access matrix part for accommodation (Shape 4): the bed confirmers' overview and confirm
page, the Blocks tab, a volunteer's own request and the proof files. The world's tournament
offers no beds, so its approver groups confirm nothing here; the approver-group confirmers and the
proof file owners are in test_accommodation.py."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import CapabilityRule, Outcome, Rule

_CONFIRMERS = Rule(
    lambda c, w: Cap.TOURNAMENT_VOLUNTEERS_MANAGE in c.caps(None),
    "the bed confirmers (core.people.accommodation.confirm_side): those who manage all "
    "volunteers, and an approver group's members while the tournament offers beds, which the "
    "world's tournament does not (test_accommodation.py has them)",
)

CAPABILITIES = {
    "tournament:accommodation_blocks": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
}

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
