"""Single-elim (seeded bracket) fixture generator — spec §7.3, issue #23.

See ``docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md``.
"""

from __future__ import annotations

from django.db import transaction

from core.models import Stage
from soccer.fixtures.common import actor_context
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM


def generate_single_elim(stage, *, actor=None):
    """Generate single-elim fixtures for ``stage``.

    See the design doc for the full flow. Runs inside a single
    ``transaction.atomic()`` block with ``SELECT FOR UPDATE`` on the
    Stage row — concurrent generators serialise here (real guarantee
    on PostgreSQL; documented no-op on SQLite).
    """
    with transaction.atomic(), actor_context(actor):
        locked_stage = Stage.objects.select_for_update().select_related("league").get(pk=stage.pk)
        _assert_stage_type_is_se(locked_stage)
        return []


def _assert_stage_type_is_se(stage):
    if stage.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a single-elim stage (stage_type={stage.stage_type!r})."
        )
