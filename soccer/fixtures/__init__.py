"""Fixture generators — soccer.

Public surface:

- ``generate_fixtures`` — type-dispatcher (spec §7, issue #53)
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
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)


def generate_fixtures(stage, *, actor=None):
    """Dispatch to the correct per-type generator for ``stage``.

    Returns the per-type generator's native return value —
    ``list[Match]`` for RR and SE, ``StageRound`` for Swiss. Callers
    that need a homogeneous count must branch on the return type
    themselves (see ``core.fixture_generation_views._summarise``).

    Raises ``FixtureGenerationError`` for an unrecognised
    ``stage.stage_type`` so a corrupted row surfaces loudly rather
    than silently doing nothing. The per-type generators each raise
    the same error class for their own guard failures, so callers
    need to catch only one exception type.
    """
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return generate_round_robin(stage, actor=actor)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return generate_swiss_round(stage, actor=actor)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return generate_single_elim(stage, actor=actor)
    raise FixtureGenerationError(
        f"Stage {stage.name!r} has unsupported stage_type={stage.stage_type!r}."
    )


__all__ = [
    "FixtureGenerationError",
    "generate_fixtures",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
    "resolve_downstream_placeholders",
]
