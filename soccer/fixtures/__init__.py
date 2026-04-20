"""Fixture generators — soccer.

Public surface:

- ``generate_round_robin`` (spec §7.1, issue #20)
- ``FixtureGenerationError`` (shared base — Swiss #22 and SE #23 will
  raise the same type)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.round_robin import generate_round_robin

__all__ = ["FixtureGenerationError", "generate_round_robin"]
