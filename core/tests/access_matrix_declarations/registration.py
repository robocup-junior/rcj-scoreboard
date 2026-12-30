"""The access matrix part for registration: the page for the organizers of an international
tournament, and the Cvent file (``core.people.registration.works_cases``). The visa letters are the
organizers'; the readers of one letter are in test_visa_letters.py."""

from __future__ import annotations

from core.people.approval_models import ApprovalMode
from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import (
    Outcome,
    Rule,
    holds,
)


def _organizes_international(c, w):
    return w.tournament.approval_mode == ApprovalMode.INTERNATIONAL and holds(
        c, Cap.TOURNAMENT_SETTINGS, None
    )


EXCEPTIONS = {
    "tournament:registration": Rule(
        _organizes_international, "the organizers of an international tournament"
    ),
    "tournament:registration_export": Rule(
        _organizes_international, "the organizers of an international tournament"
    ),
    "tournament:visa_letters": Rule(
        lambda c, w: (
            w.tournament.approval_mode == ApprovalMode.INTERNATIONAL
            and holds(c, Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None)
        ),
        "those who manage all volunteers of an international tournament (test_visa_letters.py)",
    ),
    "tournament:visa_letter_file": Rule(
        lambda c, w: False,
        "the letter's volunteer and those who manage all volunteers only, a 404 for everyone else; "
        "the world has no letter (test_visa_letters.py has the readers)",
        denied=Outcome.NOT_FOUND,
        get_only=True,
    ),
}
