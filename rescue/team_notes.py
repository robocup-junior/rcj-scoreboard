"""Review a run's comment before the team runs again (#141), as ``soccer.results.team_notes``
does for matches. A run's comment is about its one team."""

from django.db.models import Exists, F, OuterRef
from django.db.models.functions import Trim

from rescue.models import RescueRun, RunNoteReview


def is_reviewable(run) -> bool:
    return bool(run.status in RescueRun.FINISHED_STATUSES and run.team_id and run.comment.strip())


def pending_reviews(tournament) -> list[RescueRun]:
    """Finished runs with an unreviewed comment whose team has a run still to come or under
    way, the soonest first. ``next_start`` is that run's start (None before it has one)."""
    runs = RescueRun.objects.filter(stage__league__tournament=tournament)
    reviewed = RunNoteReview.objects.filter(
        run=OuterRef("pk"), team=OuterRef("team_id"), reviewed_comment=OuterRef("comment")
    )
    pending = list(
        runs.filter(status__in=RescueRun.FINISHED_STATUSES, team__isnull=False)
        .alias(text=Trim("comment"))
        .exclude(text="")
        .exclude(Exists(reviewed))
        .select_related("stage__league", "team")
    )
    if not pending:
        return []
    starts = {}
    upcoming = runs.filter(
        team_id__in={run.team_id for run in pending},
        status__in=RescueRun.OPEN_STATUSES,
    ).order_by(F("start_time").asc(nulls_last=True))
    for team_id, start in upcoming.values_list("team_id", "start_time"):
        starts.setdefault(team_id, start)
    out = []
    for run in pending:
        if run.team_id in starts:
            run.next_start = starts[run.team_id]
            out.append(run)
    return sorted(out, key=lambda r: (r.next_start is None, r.next_start, r.number))


def judge_notes(run):
    """The confirmed notes about the team of a run still to be judged, newest first. A
    changed comment needs a fresh review; reopening its run takes the note out of
    circulation."""
    if run.status not in RescueRun.OPEN_STATUSES or not run.team_id:
        return RunNoteReview.objects.none()
    return (
        RunNoteReview.objects.filter(
            team_id=run.team_id,
            run__team_id=run.team_id,
            run__status__in=RescueRun.FINISHED_STATUSES,
            reviewed_comment=F("run__comment"),
        )
        .exclude(note="")
        .select_related("team", "run__stage__league")
        .order_by("-reviewed_at")
    )
