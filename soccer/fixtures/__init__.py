"""Fixture generators — soccer.

Public surface:

- ``generate_round_robin`` (spec §7.1, issue #20)
- ``generate_swiss_round`` (spec §7.2, issue #22)
- ``generate_single_elim`` (spec §7.3, issue #23)
- ``resolve_downstream_placeholders`` (spec §10.5, issue #24)
- ``FixtureGenerationError`` (shared base)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.single_elim import generate_single_elim
from soccer.fixtures.swiss import generate_swiss_round

__all__ = [
    "FixtureGenerationError",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
    "resolve_downstream_placeholders",
]
