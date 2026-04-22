"""Cross-table soccer orchestration services.

This package holds services that sit above the table-shape code in
``core/`` and the pairing/bracket algorithms in ``soccer/fixtures/``.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedResult,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
    auto_seed_from_source,
)

__all__ = [
    "AutoSeedError",
    "AutoSeedResult",
    "AutoSeedTieAtCut",
    "ConfirmedCutSnapshot",
    "auto_seed_from_source",
]
