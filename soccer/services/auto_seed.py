"""Auto-seed from previous stage (#25).

Populates a target Single-Elim stage's StageEntry rows with seeds
from the source stage's standings. Does NOT generate fixtures —
fixture generation is a separate service call.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.models import Stage, StageEntry, Team, User
    from soccer.standings import Row


class AutoSeedError(Exception):
    """Host-facing auto-seed failure. The message is shown verbatim."""


class AutoSeedTieAtCut(AutoSeedError):
    """Fallback decided qualification at the cut line; host must confirm.

    Carries the tied teams, the cut position (``N``), and the full
    ranked source standings so the confirm template can render a
    table of the affected rows.
    """

    def __init__(
        self,
        tied_teams: list[Team],
        cut_position: int,
        source_rows: list[Row],
    ):
        self.tied_teams = tied_teams
        self.cut_position = cut_position
        self.source_rows = source_rows
        names = ", ".join(t.name for t in tied_teams)
        super().__init__(
            f"Tie at qualification cut ({cut_position}): {names}. "
            f"Host must confirm before fixtures are seeded."
        )


@dataclass(frozen=True)
class AutoSeedResult:
    """Return value on successful commit.

    ``entries`` is the freshly-inserted StageEntry list, seed-ordered.
    ``tied_at_cut`` is non-empty iff the caller passed
    ``confirm_tied=True`` on an actual tie; empty on clean seeds.
    """

    entries: list[StageEntry]
    tied_at_cut: list[Team]


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_tied: bool = False,
    actor: User | None = None,
) -> AutoSeedResult:
    """Populate ``target_stage`` StageEntry rows from source standings.

    See the design doc for the full flow. Filled in by subsequent
    tasks; this stub raises NotImplementedError so the skeleton is
    importable without encoding half-finished behaviour.
    """
    raise NotImplementedError
