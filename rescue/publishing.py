"""What the public sees of a Rescue league: the scores of the rounds the committee published
(``RescuePublishing``, ``RescuePublishedRound``) and, once published, the Overall ranking.

Nothing is public by default. Stage rankings (ranks, sums of best runs) are never public; the
public gets, per stage with a published round, a table of team x published round with the counting
run's score, and the league's Overall ranking after the committee publishes it
(``League.final_ranking_published_at``, the same switch soccer uses for its final ranking), with
the places set by hand (``rescue.place_overrides``) and their mark, never their reason.
"""

from dataclasses import dataclass

from auditlog.models import LogEntry
from django.utils import timezone

from core.activity.audit import created_changes, log_bulk
from core.models import Stage
from core.numbering import natural_name_key
from rescue import place_overrides
from rescue.models import RescuePublishedRound, RescuePublishing, RescueRound, RescueRun
from rescue.ranking import counting_runs, effective_score, normalized_scores
from rescue.ranking_overall import compute_overall


@dataclass
class RoundTable:
    stage: Stage
    rounds: list
    #: ``(team, [score or None per round])`` by team name.
    rows: list
    normalized: bool


def publishing_of(league) -> RescuePublishing:
    """The league's publishing settings; the defaults (unsaved) without any."""
    return RescuePublishing.objects.filter(league=league).first() or RescuePublishing(league=league)


def stage_rounds(stage) -> list:
    """The rounds with at least one run in ``stage``, in natural order (R2 before R10)."""
    return sorted(RescueRound.objects.filter(runs__stage=stage).distinct(), key=natural_name_key)


def save_published_rounds(stage, round_ids) -> None:
    """Make exactly ``round_ids`` (those with a run in ``stage``) the published rounds of it."""
    wanted = {r.pk for r in stage_rounds(stage)} & {int(i) for i in round_ids if str(i).isdigit()}
    held = set(RescuePublishedRound.objects.filter(stage=stage).values_list("round_id", flat=True))
    RescuePublishedRound.objects.filter(stage=stage, round_id__in=held - wanted).delete()
    created = RescuePublishedRound.objects.bulk_create(
        RescuePublishedRound(stage=stage, round_id=pk) for pk in wanted - held
    )
    # bulk_create skips auditlog: one CREATE entry per published round.
    log_bulk(created, action=LogEntry.Action.CREATE, changes_for=created_changes)


def published_stages(leagues) -> dict[int, list]:
    """``{league pk: [stages]}``: the stages with a published round, in stage order. One query."""
    shown = {league.pk: [] for league in leagues}
    stages = (
        Stage.objects.filter(league__in=list(shown), rescue_published_rounds__isnull=False)
        .distinct()
        .order_by("order", "pk")
    )
    for stage in stages:
        shown[stage.league_id].append(stage)
    return shown


def round_tables(league) -> list[RoundTable]:
    """The public round tables of ``league``: per stage with a published round, every team with a
    run in those rounds by name, and per round the counting run's score (points, or normalized per
    normalization group among the published counting runs, so an unpublished round never moves a
    shown number); ``None`` where the team has no scored run in the round."""
    settings = publishing_of(league)
    normalized = settings.score_display == RescuePublishing.Display.NORMALIZED
    published = {}
    for stage_id, round_id in RescuePublishedRound.objects.filter(stage__league=league).values_list(
        "stage_id", "round_id"
    ):
        published.setdefault(stage_id, set()).add(round_id)
    tables = []
    for stage in league.stages.filter(pk__in=published).order_by("order", "pk"):
        rounds = sorted(
            RescueRound.objects.filter(pk__in=published[stage.pk]), key=natural_name_key
        )
        runs = list(
            RescueRun.objects.filter(
                stage=stage, team__isnull=False, round__in=rounds
            ).select_related("team")
        )
        counting = counting_runs(
            [run for run in runs if run.status in RescueRun.FINISHED_STATUSES], settings.rerun_rule
        )
        shown = {run.pk: effective_score(run) for run in counting}
        if normalized:
            shown = normalized_scores(counting, shown)
        cells = {(run.team_id, run.round_id): shown[run.pk] for run in counting}
        teams = sorted({run.team for run in runs}, key=lambda team: team.name.casefold())
        rows = [(team, [cells.get((team.pk, r.pk)) for r in rounds]) for team in teams]
        tables.append(RoundTable(stage, rounds, rows, normalized))
    return tables


def overall_published(league) -> bool:
    return league.final_ranking_published_at is not None


def set_overall_published(league, published: bool) -> None:
    league.final_ranking_published_at = timezone.now() if published else None
    league.save(update_fields=["final_ranking_published_at"])


def public_overall(league):
    """The Overall ranking rows (``rescue.ranking_overall``) with the places set by hand, without
    their reasons, while published; else ``None``."""
    if not overall_published(league):
        return None
    rows = compute_overall(league).rows
    return place_overrides.apply(rows, place_overrides.overall_overrides(league), reasons=False)
