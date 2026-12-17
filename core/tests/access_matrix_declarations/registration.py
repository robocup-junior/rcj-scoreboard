"""The access matrix part for Cvent system registration (Shape 7): the cases page and the Cvent
file, both for the international side of an international tournament
(``core.people.registration.works_cases``): the junior execs and the international approvers.
The world has no international approvers; they, and the LOC refused in an international
tournament, are in test_registration.py."""

from __future__ import annotations

from core.people.approval_models import ApprovalMode
from core.tests.access_matrix_declarations.vocabulary import Rule


def _works_cases(c, w):
    """A junior execs group counts only in international mode, as for the People pages."""
    return c.junior_exec and w.tournament.approval_mode == ApprovalMode.INTERNATIONAL


_WHY = (
    "the junior execs and the international approvers of an international tournament "
    "(test_registration.py has the international approvers and the refused LOC)"
)

EXCEPTIONS = {
    "tournament:registration": Rule(_works_cases, _WHY),
    "tournament:registration_export": Rule(_works_cases, _WHY),
}
