"""The ranking of one Rescue run stage: which runs count, what they are worth and the teams' places.

A run's ``adjustment`` (percent) is applied to its score when it is read, never stored back. A stage
counts a team's runs in one of two ways (``RescueRankingConfig.count_mode``, set on the Ranking page's
Runs tab):

- ``sum``: the sum of the best N runs' scores.
- ``mean``: the mean of the best N runs' scores, each normalized against the best run of its
  normalization group (0 to 1).

Teams are ordered by that score, then by the shorter total time of the counted runs. A stage without
saved settings counts as ``default_config`` says. A team's runs of one round count once: its best or
its last run of the round, as the league's ``RescuePublishing.rerun_rule`` says (runs without a round
all count).
"""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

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
    #: The run's exact share of the best run of its normalization group (:func:`exact_shares`).
    normalized_score: Fraction
    used: bool


@dataclass(kw_only=True)
class PlacedRow:
    """A team's row in a ranking. An organizer may have set its ``rank`` by hand
    (``rescue.place_overrides``, staff views only): ``computed_place`` is the computed one,
    ``override_reason`` why and ``override_token`` the stale-save token of the override form."""

    team: object
    rank: int | None = None
    overridden: bool = False
    computed_place: int | None = None
    override_reason: str = ""
    override_token: str = ""


@dataclass(kw_only=True)
class RankingRow(PlacedRow):
    games: list[RankedGame]
    final_score: Decimal
    total_time_seconds: int


@dataclass
class Ranking:
    """``rows`` best first, and the settings they were counted under."""

    rows: list[RankingRow]
    config: RescueRankingConfig


def effective_score(run):
    """The run's score with its ``adjustment`` percentage applied."""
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


def exact_shares(runs, effective) -> dict[int, Fraction]:
    """``{run pk: 0 to 1}``: every run's share of the best run of its normalization group."""
    group_max = {}
    for run in runs:
        group = run.normalization_group
        group_max[group] = max(group_max.get(group, Decimal(0)), effective[run.pk])
    return {
        run.pk: (
            Fraction(effective[run.pk]) / Fraction(group_max[run.normalization_group])
            if group_max[run.normalization_group]
            else Fraction(0)
        )
        for run in runs
    }


def normalized_scores(runs, effective) -> dict[int, Decimal]:
    """:func:`exact_shares` as decimals, to show."""
    return {pk: _decimal(share) for pk, share in exact_shares(runs, effective).items()}


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def mean_share(shares) -> Decimal:
    """The mean of the exact ``shares`` of a team's counted runs (0 without any). It is rounded
    once, at the end, so two teams with the same mean compare as equal and their time decides."""
    return _decimal(sum(shares, Fraction(0)) / len(shares)) if shares else Decimal(0)


def share_places(rows, key) -> None:
    """Set ``rank`` of ``rows`` (best first): counted from 1, shared by rows with the same ``key``
    (1, 1, 3)."""
    rank, previous = 0, None
    for index, row in enumerate(rows, start=1):
        if key(row) != previous:
            rank, previous = index, key(row)
        row.rank = rank


def compute_ranking(stage) -> Ranking:
    """The computed ranking of ``stage`` (the places set by hand: ``rescue.place_overrides``).

    Teams with the same score and time share a ``rank``. Each row's ``games`` are sorted best first,
    ``used`` marking the best N that count toward ``final_score``.
    """
    config = ranking_config(stage)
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
    normalized_score = exact_shares(runs, effective)

    by_team = {}
    for run in runs:
        by_team.setdefault(run.team_id, []).append(run)

    def sort_key(run):
        primary = -(normalized_score[run.pk] if config.mean else effective[run.pk])
        return (primary, run.time_seconds)

    rows = []
    for team_runs in by_team.values():
        team_runs = sorted(team_runs, key=sort_key)
        games = [
            RankedGame(
                run=run,
                effective_score=effective[run.pk],
                normalized_score=normalized_score[run.pk],
                used=index < config.best_n,
            )
            for index, run in enumerate(team_runs)
        ]
        best_games = [g for g in games if g.used]
        total_time = sum(g.run.time_seconds for g in best_games)
        if config.mean:
            final = mean_share([g.normalized_score for g in best_games])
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
    return Ranking(rows, config)
