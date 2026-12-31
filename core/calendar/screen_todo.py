"""The to-do about a TV that went dead: it loaded its link today, then stopped.

A TV loads its page again at least every minute (``core.views.screens``), and each load is
written on its ``Screen``. The item leaves the list by itself when the TV loads again. A TV that
was not on today is not missed, nor is one while the tournament is private (its link shows
nothing then) or outside its hours: the time must fall in the hours of some field or room that
day (``core.calendar.hours``), and a day without hours gives no item.
"""

from __future__ import annotations

from datetime import datetime, time

from django.urls import reverse

from core.calendar.hours import TournamentHours
from core.publish.bar import ago
from core.roles import Cap
from core.scopes import ScreenScope
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from core.setup.todo_rules import DISPLAYS, TodoKind

STEP = "dead_screen"
KINDS = (
    TodoKind(
        STEP,
        "A TV at the venue has stopped loading its page",
        DISPLAYS,
        after_s=180,  # three reloads of the slowest page
        lowest=120,
        highest=3600,
        unit="it last loaded its page",
    ),
)


def items(ctx: TodoContext) -> list[TodoItem]:
    """One item per dead TV, for whoever may manage it on the Displays page."""
    tournament, now = ctx.tournament, ctx.now.astimezone(ctx.tz)
    if (
        not tournament.is_public
        or tournament.is_archived
        or not tournament.start_date <= now.date() <= tournament.end_date
        or ctx.user is None
        or Cap.SCREENS_MANAGE not in ctx.staff.caps()
    ):
        return []
    dead_after = ctx.rules.after(STEP)
    leagues = [lg for lg in ctx.leagues if Cap.SCREENS_MANAGE in ctx.staff.caps(lg)]
    dead = list(
        ScreenScope(tournament, leagues).screens.filter(
            last_seen_at__gte=datetime.combine(now.date(), time.min, tzinfo=ctx.tz),
            last_seen_at__lt=now - dead_after,
        )
    )
    if not dead or not _open(tournament, now):
        return []
    page = reverse("tournament:screens", kwargs={"slug": tournament.slug})
    return [
        ctx.item(
            key=f"screens:dead:{screen.pk}",
            league=None,
            stage=None,
            phase=PHASE_SETUP,
            step=STEP,
            title=f"Check the TV {screen.name}",
            hint=(
                f"It last loaded its page {ago(now - screen.last_seen_at)}. "
                "This goes away when the TV shows its page again."
            ),
            url=f"{page}#screen-{screen.code}",
            cap=None,
            required=True,
            during_event=True,
            due=screen.last_seen_at + dead_after,
            done=False,
            # With the time: a dismissed item comes back when the TV goes dead again.
            covers=(f"screens:u{ctx.user.pk}:{screen.pk}:{screen.last_seen_at.timestamp():.0f}",),
            own_dismissal=True,
        )
        for screen in dead
    ]


def _open(tournament, now) -> bool:
    """Whether some field or room of the tournament is open now."""
    hours = TournamentHours(tournament, tournament.fields.all())
    at = now.time()
    return any(
        start <= at < end
        for field in hours.fields
        for start, end in hours.windows(field, now.date())
    )
