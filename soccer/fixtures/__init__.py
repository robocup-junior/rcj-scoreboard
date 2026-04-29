"""Fixture generators — soccer.

Public surface:

- ``generate_fixtures`` — type-dispatcher (spec §7, issue #53)
- ``generate_round_robin`` (spec §7.1, issue #20)
- ``generate_swiss_round`` (spec §7.2, issue #22)
- ``GENERATED_MATCH_COUNT_ATTR`` — the Python instance-attribute
  name the Swiss generator stashes the post-commit match count under;
  view-side flash code reads it via ``getattr(result, ATTR, None)``.
  Defining it once keeps the producer and consumers in lock-step.
- ``generate_single_elim`` (spec §7.3, issue #23)
- ``predict_single_elim_specs`` — pure dry-run planner used by the
  fixture-generation UI to compute predicted match/round counts
  without touching the DB
- ``previous_round_status`` / ``PreviousRoundStatus`` -- pure read,
  used by the next-round confirm view to mirror the generator's
  previous-round-complete guard
- ``prior_bye_team_ids`` — pure read, used by the next-round confirm view
- ``resolve_downstream_placeholders`` (spec §10.5, issue #24)
- ``select_bye`` — pure picker, used by the next-round confirm view
- ``FixtureGenerationError`` (shared base)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.single_elim import _bracket_plan, generate_single_elim
from soccer.fixtures.swiss import (
    GENERATED_MATCH_COUNT_ATTR,
    PreviousRoundStatus,
    generate_swiss_round,
    previous_round_status,
    prior_bye_team_ids,
    select_bye,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)


def predict_single_elim_specs(*, t, bracket_size, has_bronze):
    """Return the list of ``MatchSpec`` rows the SE generator would
    emit for a stage with ``t`` active teams, ``bracket_size`` slots,
    and ``has_bronze`` set to the tournament's third-place flag.

    Pure read; does not touch the DB and does not raise on the typical
    UI inputs the fixture-generation view feeds in (the view has
    already validated bracket_size membership and the team-count
    range before calling this). Wraps ``single_elim._bracket_plan``
    with ``code_prefix=""`` so callers don't need to know about the
    label-formatting plumbing.
    """
    return _bracket_plan(t=t, bracket_size=bracket_size, has_bronze=has_bronze, code_prefix="")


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


def first_message_of(exc):
    """Return the first user-facing message from a ``FixtureGenerationError``.

    ``FixtureGenerationError`` subclasses Django's ``ValidationError``,
    which exposes a ``.messages`` list when constructed with a string
    arg. Falls back to ``str(exc)`` for the rare case where ``.messages``
    is unset (e.g. a hand-built error from a future caller).
    """
    msgs = getattr(exc, "messages", None)
    if msgs:
        return msgs[0]
    return str(exc)


__all__ = [
    "GENERATED_MATCH_COUNT_ATTR",
    "FixtureGenerationError",
    "PreviousRoundStatus",
    "first_message_of",
    "generate_fixtures",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
    "predict_single_elim_specs",
    "previous_round_status",
    "prior_bye_team_ids",
    "resolve_downstream_placeholders",
    "select_bye",
]
