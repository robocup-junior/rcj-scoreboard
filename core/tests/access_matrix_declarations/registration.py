"""The access matrix part for Cvent system registration (Shape 7): the cases page and the Cvent
file, both for whoever works the cases (``core.people.registration.WORKS_CASES``)."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import CapabilityRule

CAPABILITIES = {
    "tournament:registration": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
    "tournament:registration_export": CapabilityRule(Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None),
}
