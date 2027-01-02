"""Site tasks about the timed volunteer work (``generate_regular_notifications``): one tournament's
runs keep failing at a step. See :mod:`core.site_tasks`.

The command counts the failed runs in a row of each tournament (``core.TimedWorkStreak``); the
scheduler's runs and "Run now" count alike, and a run where every step worked ends the count. The
error itself is only in the server log, so the item points there and to "Run now" on the Sending
messages page, which tries again at once.
"""

from __future__ import annotations

from django.urls import reverse
from django.utils.dateformat import format as date_format

from core.models import TimedWorkStreak
from core.models.hours import tournament_tz
from core.setup.todo_rules import SITE, TodoKind
from core.site_tasks import SiteTask

KINDS = (
    TodoKind(
        "timed_work_failing",
        "The timed work for volunteers keeps failing",
        SITE,
        limit=3,
        lowest=1,
        highest=20,
        unit="runs in a row",
        site=True,
        urgent=True,
    ),
)


def tasks(now, rules) -> list[SiteTask]:
    if not rules.on("timed_work_failing"):
        return []
    streaks = (
        TimedWorkStreak.objects.filter(
            failed_runs__gte=rules.limit("timed_work_failing"), tournament__is_archived=False
        )
        .select_related("tournament")
        .order_by("started_at", "pk")
    )
    url = reverse("core:mail_sending")
    return [
        SiteTask(
            step="timed_work_failing",
            case=f"{streak.tournament_id}:{streak.started_at.isoformat()}",
            title=(
                f"The timed work for {streak.tournament.name} failed {streak.failed_runs} runs "
                f"in a row, last at the step \u201c{streak.last_step}\u201d."
            ),
            action=(
                f"Failing since {_in_zone(streak)}: read the error in the server log "
                f"(\u201cTimed work failed for tournament {streak.tournament_id}\u201d), fix it, "
                "then try again with Run now."
            ),
            url=url,
            link_text="Sending messages",
        )
        for streak in streaks
    ]


def _in_zone(streak) -> str:
    """When the streak started, in the tournament's zone, which it names."""
    moment = streak.started_at.astimezone(tournament_tz(streak.tournament))
    return date_format(moment, "D j M H:i T")
