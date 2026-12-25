"""Whether the scheduled backups are keeping up, for the backup page and the home page."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db.models import Max

from core.backups.models import BackupRun
from core.models import Tournament, tournament_tz

Kind = BackupRun.Kind

#: The daily dump runs at 02:00; two hours of slack before it counts as missed.
DAILY_LIMIT = timedelta(hours=26)
#: In a tournament window a snapshot starts every five minutes (live, or the hourly at :00).
SNAPSHOT_LIMIT = timedelta(minutes=15)
#: In a tournament window an hourly snapshot starts every hour but 02:00, where the daily runs.
HOURLY_LIMIT = timedelta(hours=2)


@dataclass(frozen=True)
class Health:
    level: str  # the pill class: "ok", "warn" or "danger"
    problems: tuple[str, ...] = ()


def tournament_requested(now: datetime) -> bool:
    """Whether some tournament wants snapshots now: from the day before it goes live to the day
    after it ends, in its own zone."""
    tournaments = Tournament.objects.filter(is_archived=False, goes_live_on__isnull=False)
    for event in tournaments.only("slug", "timezone", "goes_live_on", "end_date"):
        today = now.astimezone(tournament_tz(event)).date()
        if event.goes_live_on - timedelta(days=1) <= today <= event.end_date + timedelta(days=1):
            return True
    return False


def backup_health(
    last_good: dict[str, datetime], *, any_run: bool, in_window: bool, now: datetime
) -> Health:
    """``last_good``: the start of the newest successful run of each kind that has one."""
    if not any_run:
        return Health("warn", ("No backup has run yet.",))

    def missed(kinds, limit):
        starts = [last_good[kind] for kind in kinds if kind in last_good]
        return not starts or now - max(starts) > limit

    problems = []
    if missed([Kind.DAILY], DAILY_LIMIT):
        problems.append("No daily backup in the last 26 hours.")
    if in_window:
        if missed([Kind.LIVE, Kind.HOURLY, Kind.DAILY], SNAPSHOT_LIMIT):
            problems.append("No snapshot in the last 15 minutes, during a tournament.")
        if missed([Kind.HOURLY, Kind.DAILY], HOURLY_LIMIT):
            problems.append("No hourly snapshot in the last 2 hours, during a tournament.")
    return Health("danger" if problems else "ok", tuple(problems))


def last_good_runs() -> dict[str, datetime]:
    rows = BackupRun.objects.filter(status=BackupRun.Status.OK).order_by().values("kind")
    return {row["kind"]: row["last"] for row in rows.annotate(last=Max("started_at"))}


def current_health(now: datetime) -> Health:
    return backup_health(
        last_good_runs(),
        any_run=BackupRun.objects.exists(),
        in_window=tournament_requested(now),
        now=now,
    )
