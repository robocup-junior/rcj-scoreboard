"""Optional automatic pairing of the next Swiss round.

Called after a result save. When the stage has ``auto_pair_next_round`` on and the save
completed the latest round, the next round is paired with the normal pairing service
(archive lock and audit log included). The new matches stay internal and unplaced; a
to-do (``swiss_round_ready``) tells the host to place and publish them.
"""

from __future__ import annotations

import logging

from core.archive import TournamentArchived
from core.models import StageRound
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures, review_fixtures
from soccer.models import STAGE_TYPE_SWISS, Match

logger = logging.getLogger(__name__)


def auto_pair_next_round(match: Match, *, actor) -> StageRound | None:
    """Pair the round after ``match``'s when its round just completed; None when nothing ran.

    Best effort: the result is already saved, so any failure is logged and swallowed.
    """
    stage = match.stage
    if stage.stage_type != STAGE_TYPE_SWISS or match.stage_round_id is None:
        return None
    try:
        config = stage.soccer_config
    except Exception:  # no config row: nothing to read the setting from
        return None
    if not config.auto_pair_next_round or not config.swiss_rounds:
        return None
    latest = (
        StageRound.objects.filter(stage=stage, paired_at__isnull=False).order_by("-index").first()
    )
    # Only the newest paired round triggers: re-saving an older result pairs nothing.
    if latest is None or latest.pk != match.stage_round_id or latest.index >= config.swiss_rounds:
        return None
    try:
        try:
            review_fixtures(stage)
        except FixtureGenerationError:  # outstanding matches, no feasible pairing, ...
            return None
        # Pairs "whatever the stage plans now": the preview is not shown to anyone. Planned
        # rows are filled and kept: nothing is deleted or unassigned where nobody looks.
        return generate_fixtures(stage, actor=actor, keep_planned=True).round
    except TournamentArchived:
        return None
    except Exception:
        logger.exception("Automatic pairing of the next Swiss round failed for stage %s", stage.pk)
        return None
