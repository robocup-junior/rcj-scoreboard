"""The access matrix part for artwork files (#748): downloads of the badge and standings artwork,
the uploaded originals and the files Activity names after a replace."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import CapabilityRule

CAPABILITIES = {
    "tournament:artwork_file": CapabilityRule(Cap.TOURNAMENT_SETTINGS, None),
}
