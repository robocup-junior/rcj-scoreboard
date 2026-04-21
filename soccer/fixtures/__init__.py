"""Fixture generators — soccer.

Public surface:

- ``generate_round_robin`` (spec §7.1, issue #20)
- ``generate_swiss_round`` (spec §7.2, issue #22)
- ``FixtureGenerationError`` (shared base)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.swiss import generate_swiss_round

__all__ = [
    "FixtureGenerationError",
    "generate_round_robin",
    "generate_swiss_round",
]
