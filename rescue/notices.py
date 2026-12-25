"""The Rescue runs as the items notifications track (``core.notifications.items``)."""

from core.models import Stage
from core.notifications import reminders
from core.notifications.items import Item
from rescue.models import RescueRun


def runs_with_a_team(tournament, *, drafts: bool = False):
    """The tournament's Rescue runs that have a team: those of stages that are not drafts, or,
    with ``drafts``, only those of draft stages (staff counts them, teams are told nothing).

    Rescue keeps ``Stage.status``: its runs are still gated by it."""
    runs = RescueRun.objects.filter(stage__league__tournament=tournament, team__isnull=False)
    if drafts:
        runs = runs.filter(stage__status=Stage.Status.DRAFT)
    else:
        runs = runs.exclude(stage__status=Stage.Status.DRAFT)
    return runs.select_related("field", "round", "stage", "team")


def run_item(run) -> Item:
    return Item(
        key=f"rescue.run:{run.pk}",
        scope=("team", run.team_id),
        title="Rescue run" + (f", {run.round.name}" if run.round else ""),
        start=run.start_time,
        fp={
            "start": run.start_time.isoformat() if run.start_time else None,
            "field": run.field.name,
            "round": run.round.name if run.round else "",
            "team": run.team.name,
            "status": run.status,
        },
        finished=run.status in RescueRun.FINISHED_STATUSES,
        category=reminders.MATCH,
        discipline="rescue",
        league_id=run.stage.league_id,
        team_id=run.team_id,
        rule_key=f"rescue.run:{run.pk}",
    )


def notices(tournament) -> list[Item]:
    return [run_item(run) for run in runs_with_a_team(tournament)]
