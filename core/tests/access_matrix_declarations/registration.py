"""The access matrix part for Cvent system registration (Shape 7): the cases page and the Cvent
file, both for the international side of an international tournament
(``core.people.registration.works_cases``): the junior execs and the international approvers.
The world's tournament is not international, so nobody opens them here; the international cases,
and that the LOC is refused there, are in test_registration.py."""

from __future__ import annotations

from core.tests.access_matrix_declarations.vocabulary import Rule

_WHY = (
    "the junior execs and the international approvers of an international tournament, which the "
    "world's tournament is not (test_registration.py has those callers and the refused LOC)"
)

EXCEPTIONS = {
    "tournament:registration": Rule(lambda c, w: False, _WHY),
    "tournament:registration_export": Rule(lambda c, w: False, _WHY),
}
