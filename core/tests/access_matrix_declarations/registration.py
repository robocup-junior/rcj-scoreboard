"""The access matrix part for Cvent system registration (Shape 7): the cases page and the Cvent
file, both for the international side of an international tournament
(``core.people.registration.works_cases``): the junior execs and the international approvers.
The world has no international approvers; they, and the LOC refused in an international
tournament, are in test_registration.py. The visa letters are the organizers'; the readers of one
letter are in test_visa_letters.py."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import (
    CapabilityRule,
    Outcome,
    Rule,
    junior_exec,
)

_WHY = (
    "the junior execs and the international approvers of an international tournament "
    "(test_registration.py has the international approvers and the refused LOC)"
)

CAPABILITIES = {
    "tournament:visa_letters": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
}

EXCEPTIONS = {
    "tournament:registration": Rule(junior_exec, _WHY),
    "tournament:registration_export": Rule(junior_exec, _WHY),
    "tournament:visa_letter_file": Rule(
        lambda c, w: False,
        "the letter's volunteer and those who manage all volunteers only, a 404 for everyone else; "
        "the world has no letter (test_visa_letters.py has the readers)",
        denied=Outcome.NOT_FOUND,
        get_only=True,
    ),
}
