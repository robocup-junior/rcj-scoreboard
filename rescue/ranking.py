"""Rescue ranking/standings computation.

Ports the CMS ``routes/api/ranking.js`` algorithm (validated against the
*current* source, ``rcj-rescue-cms-1``): adjustment applied on read (never
stored back), per-normalization-group max-score normalization for the
normalized ranking modes, best-N game selection per team with a
(score, time) tiebreak, and a final per-team ranking sorted the same way.

All four source ranking modes are supported:

- ``SUM_OF_BEST_N_GAMES``
- ``MEAN_OF_NORMALIZED_BEST_N_GAMES``
- ``MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT`` (0.8 * normalized
  game mean + 0.2 * document review score, both ~0..1-scaled -- source:
  ``routes/api/ranking.js:210-211``; document score via
  ``rescue.review.compute_document_score``)
- ``GAMES_DOCUMENT_CHALLENGE`` (0.6 * normalized game mean + 0.2 * document
  review score + 0.2 * Technical Challenge score, source:
  ``routes/api/ranking.js:213-214``; Technical Challenge score via
  ``rescue.technical_challenge.compute_technical_challenge_score``, itself
  normalized 0..1 against the league's max raw score)

Per-run victim tallies (the source's NL ``liveVictim``/``deadVictim`` lists
and WL ``rescueOrder``) are also out of scope: scoreboard's ``RescueRun``
stores a single aggregate ``score``/``raw_score`` per run (Phase 3's tile-
by-tile judge-scoring UI was not ported), so there is no per-victim detail
to tally. Ranking by score/time is unaffected by this.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
from rescue.models import RescueRankingConfig, RescueRun

#: Only runs that actually took place count toward the ranking. PENDING/
#: READY runs are still scheduled and CANCELLED runs never happened; letting
#: their zero scores into the best-N list would drag down normalized means.
RANKED_RUN_STATUSES = (
    RescueRun.Status.RUNNING,
    RescueRun.Status.SCORED,
    RescueRun.Status.SIGNED,
)


@dataclass
class RankedGame:
    run: RescueRun
    effective_score: Decimal
    normalized_score: Decimal | None
    used: bool


@dataclass
class RankingRow:
    team: object
    games: list = field(default_factory=list)
    final_score: Decimal = Decimal(0)
    total_time_seconds: int = 0
    rank: int = 0


def effective_score(run):
    """Apply the judge-editable ``adjustment`` percentage to ``score`` at
    read time -- never stored back (source: ``ranking.js`` line 73,
    ``run.score = Decimal(run.score).times((run.adjustment + 100) / 100)``).
    """
    return Decimal(run.score) * (Decimal(run.adjustment) + 100) / Decimal(100)


def _document_scores(league):
    """``{team_id: Decimal}`` document scores for the whole league, one pass."""
    from rescue.review import _document_scores_for_league

    return {
        team_id: entry["score"] for team_id, entry in _document_scores_for_league(league).items()
    }


def _technical_challenge_scores(league):
    """``{team_id: Decimal}`` normalized Technical Challenge scores, summed
    across the league's challenge stages -- the league-wide equivalent of
    ``rescue.technical_challenge.compute_technical_challenge_score``."""
    from rescue.technical_challenge import compute_technical_challenge_scores

    totals = {}
    stages = league.stages.filter(
        league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
    )
    for challenge_stage in stages:
        for team_id, entry in compute_technical_challenge_scores(challenge_stage).items():
            totals[team_id] = totals.get(team_id, Decimal(0)) + entry["score"]
    return totals


def compute_ranking(stage, *, config=None):
    """Return ``(rows, mode, best_n)`` for ``stage``.

    ``rows`` is the final per-team ranking, best-first, each with ``rank``
    set. Each row's ``games`` list is sorted best-first with ``.used``
    marking the best-N games that count toward ``final_score`` -- mirrors
    the source's ``used`` flag on each game row.
    """
    mode = config.mode if config else RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES
    best_n = config.best_n if config else 20
    document_blend = (
        mode == RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES_NORMALIZED_DOCUMENT
    )
    challenge_blend = mode == RescueRankingConfig.Mode.GAMES_DOCUMENT_CHALLENGE
    normalized = (
        mode == RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES
        or document_blend
        or challenge_blend
    )

    runs = list(
        RescueRun.objects.filter(
            stage=stage, team__isnull=False, status__in=RANKED_RUN_STATUSES
        ).select_related("team", "round")
    )

    document_scores = _document_scores(stage.league) if document_blend or challenge_blend else {}
    challenge_scores = _technical_challenge_scores(stage.league) if challenge_blend else {}

    effective = {run.pk: effective_score(run) for run in runs}

    normalized_score = {}
    if normalized:
        group_max = {}
        for run in runs:
            group = run.normalization_group
            current = group_max.get(group, Decimal(0))
            if effective[run.pk] > current:
                group_max[group] = effective[run.pk]
        for run in runs:
            group = run.normalization_group
            max_in_group = group_max.get(group, Decimal(0))
            normalized_score[run.pk] = (
                (effective[run.pk] / max_in_group) if max_in_group else Decimal(0)
            )

    by_team = {}
    for run in runs:
        by_team.setdefault(run.team_id, []).append(run)

    def sort_key(run):
        primary = -(normalized_score[run.pk] if normalized else effective[run.pk])
        return (primary, run.time_seconds)

    rows = []
    for team_runs in by_team.values():
        team_runs = sorted(team_runs, key=sort_key)
        games = [
            RankedGame(
                run=run,
                effective_score=effective[run.pk],
                normalized_score=normalized_score.get(run.pk),
                used=index < best_n,
            )
            for index, run in enumerate(team_runs)
        ]
        best_games = [g for g in games if g.used]
        total_time = sum(g.run.time_seconds for g in best_games)
        if normalized:
            total_normalized = sum((g.normalized_score for g in best_games), Decimal(0))
            final = (total_normalized / len(best_games)) if best_games else Decimal(0)
        else:
            final = sum((g.effective_score for g in best_games), Decimal(0))

        team_id = team_runs[0].team_id
        if document_blend:
            document_score = document_scores.get(team_id, Decimal(0))
            final = Decimal("0.8") * final + Decimal("0.2") * document_score
        elif challenge_blend:
            document_score = document_scores.get(team_id, Decimal(0))
            challenge_score = challenge_scores.get(team_id, Decimal(0))
            final = (
                Decimal("0.6") * final
                + Decimal("0.2") * document_score
                + Decimal("0.2") * challenge_score
            )

        rows.append(
            RankingRow(
                team=team_runs[0].team,
                games=games,
                final_score=final,
                total_time_seconds=total_time,
            )
        )

    rows.sort(key=lambda r: (-r.final_score, r.total_time_seconds))
    for index, row in enumerate(rows, start=1):
        row.rank = index

    return rows, mode, best_n
