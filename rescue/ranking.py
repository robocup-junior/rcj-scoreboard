"""Rescue ranking/standings computation.

Ports the CMS ``routes/api/ranking.js`` algorithm (validated against the
*current* source, ``rcj-rescue-cms-1``): adjustment applied on read (never
stored back), per-normalization-group max-score normalization, best-N run
selection per team with a (score, time) tiebreak, and a final per-team
ranking sorted the same way.

A stage counts a team's runs in one of two ways (``RescueRankingConfig.count_mode``,
set on the Ranking page's Runs tab):

- ``sum``: the sum of the best N runs' scores.
- ``mean``: the mean of the best N runs' scores, each normalized against the best run of its
  normalization group (0 to 1).

A stage without saved settings counts as ``default_config`` says: Line and Maze (and their
Entry leagues) the mean of the best 7, Simulation the sum of the best 20.

A team's runs of one round count once: its best or its last run of the round, as the league's
``RescuePublishing.rerun_rule`` says (runs without a round all count).

The league's Overall ranking (``compute_overall``) weighs the run stages, the Technical
Challenge stage and the documents against each other, in percent, as set on the Ranking page.

Per-run victim tallies (the source's NL ``liveVictim``/``deadVictim`` lists
and WL ``rescueOrder``) are out of scope: the ranking reads only each
run's aggregate ``score``/``time_seconds``; the judge event log
(``RescueRun.judge_log``) is not tallied here.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from rescue.constants import RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescuePublishing, RescueRankingConfig, RescueRun

#: The stage types (Line, Line Entry, Maze, Maze Entry) whose runs count, by default, as the
#: mean of the normalized best ``MEAN_BEST_N``: the rules' ranking. Simulation keeps the model
#: defaults (the sum of the best 20) until the Rescue people give its values.
MEAN_DEFAULT_STAGE_TYPES = frozenset({RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE})
MEAN_BEST_N = 7


def default_config(stage) -> RescueRankingConfig:
    """An unsaved config holding how ``stage`` counts its runs without saved settings."""
    if stage.stage_type in MEAN_DEFAULT_STAGE_TYPES:
        return RescueRankingConfig(
            stage=stage, count_mode=RescueRankingConfig.Counting.MEAN, best_n=MEAN_BEST_N
        )
    return RescueRankingConfig(stage=stage)


def ranking_config(stage) -> RescueRankingConfig:
    """``stage``'s saved config, else its unsaved ``default_config``."""
    return RescueRankingConfig.objects.filter(stage=stage).first() or default_config(stage)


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
    #: An organizer set ``rank`` by hand (``rescue.place_overrides``): ``computed_place`` is the
    #: computed one, ``override_reason`` why.
    overridden: bool = False
    computed_place: int | None = None
    override_reason: str = ""


def effective_score(run):
    """Apply the judge-editable ``adjustment`` percentage to ``score`` at
    read time -- never stored back (source: ``ranking.js`` line 73,
    ``run.score = Decimal(run.score).times((run.adjustment + 100) / 100)``).
    """
    return Decimal(run.score) * (Decimal(run.adjustment) + 100) / Decimal(100)


def rerun_rule_of(league_id):
    """The league's ``RescuePublishing.Rerun`` value (best run counts without a setting)."""
    rule = RescuePublishing.objects.filter(league_id=league_id).values_list("rerun_rule", flat=True)
    return rule.first() or RescuePublishing.Rerun.BEST


def counting_runs(runs, rule):
    """``runs`` with each team's runs of one round cut to the counting one: the best (highest
    score, then shorter time) or the last (latest start, then latest created) per ``rule``."""
    per_round, loose = {}, []
    for run in runs:
        if run.round_id is None:
            loose.append(run)
        else:
            per_round.setdefault((run.team_id, run.round_id), []).append(run)

    def best(run):
        return (effective_score(run), -run.time_seconds, -run.pk)

    def last(run):
        return (run.start_time.timestamp() if run.start_time else float("-inf"), run.pk)

    pick = last if rule == RescuePublishing.Rerun.LAST else best
    return loose + [max(group, key=pick) for group in per_round.values()]


def normalized_scores(runs, effective):
    """``{run pk: 0 to 1}``: every run's share of the best run of its normalization group."""
    group_max = {}
    for run in runs:
        group = run.normalization_group
        group_max[group] = max(group_max.get(group, Decimal(0)), effective[run.pk])
    return {
        run.pk: (
            effective[run.pk] / group_max[run.normalization_group]
            if group_max[run.normalization_group]
            else Decimal(0)
        )
        for run in runs
    }


def share_places(rows, key) -> None:
    """Set ``rank`` of ``rows`` (best first): counted from 1, shared by rows with the same ``key``
    (1, 1, 3)."""
    rank, previous = 0, None
    for index, row in enumerate(rows, start=1):
        if key(row) != previous:
            rank, previous = index, key(row)
        row.rank = rank


def compute_ranking(stage, *, config=None):
    """Return ``(rows, count_mode, best_n)`` for ``stage``.

    ``rows`` is the final per-team ranking, best-first, each with ``rank``
    set (teams with the same score and time share it). Each row's ``games``
    list is sorted best-first with ``.used`` marking the best-N games that
    count toward ``final_score`` -- mirrors the source's ``used`` flag on
    each game row. Without ``config`` the stage counts as
    ``default_config`` says.
    """
    config = config or default_config(stage)
    count_mode, best_n = config.count_mode, config.best_n
    normalized = count_mode == RescueRankingConfig.Counting.MEAN

    runs = counting_runs(
        RescueRun.objects.filter(
            stage=stage, team__isnull=False, status__in=RescueRun.PLAYED_STATUSES
        )
        .select_related("team", "round")
        .defer("judge_log"),
        rerun_rule_of(stage.league_id),
    )

    effective = {run.pk: effective_score(run) for run in runs}
    # Every run's share of its group's best run (0 to 1): the score of the mean mode and the
    # run part of the Overall tie-break, whatever the stage counts.
    normalized_score = normalized_scores(runs, effective)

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

        rows.append(
            RankingRow(
                team=team_runs[0].team,
                games=games,
                final_score=final,
                total_time_seconds=total_time,
            )
        )

    def place(row):
        return (-row.final_score, row.total_time_seconds)

    rows.sort(key=place)
    share_places(rows, place)

    return rows, count_mode, best_n
