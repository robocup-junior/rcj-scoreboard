"""The context of the staff dashboard's timeline: which moment of the tournament it is, and the
sections of that moment."""

from core.dashboard.needs import needs_you
from core.dashboard.podiums import podiums
from core.dashboard.progress import rings
from core.dashboard.schedule import day_view, digest, weeks_view
from core.models import tournament_tz
from core.web.landing import tournament_status

PROGRESS_TITLES = {"upcoming": "Progress", "live": "Progress today", "past": "Final tally"}


def phase_of(tournament, now) -> tuple[str, str]:
    """``("upcoming" | "live" | "past", the head's chip)`` on the tournament's own calendar."""
    today = now.astimezone(tournament_tz(tournament)).date()
    phase, days = tournament_status(tournament, today)
    if phase == "upcoming":
        return phase, f"{days} day{'s' if days != 1 else ''} to go"
    if phase == "live":
        number = (today - tournament.start_date).days + 1
        total = (tournament.end_date - tournament.start_date).days + 1
        return phase, f"Day {number} of {total}"
    return phase, "Finished"


def timeline_context(
    tournament, *, request, staff, todo_ctx, todos, said_above, wizard_line
) -> dict:
    """``todo_ctx`` is the request's loaded ``TodoContext`` and ``todos`` every to-do it gave."""
    now, leagues = todo_ctx.now, todo_ctx.leagues
    phase, chip = phase_of(tournament, now)
    ctx = {
        "phase": phase,
        "phase_chip": chip,
        "progress_title": PROGRESS_TITLES[phase],
        "as_of": now.astimezone(tournament_tz(tournament)),
        "rings": rings(
            tournament,
            phase=phase,
            staff=staff,
            leagues=leagues,
            team_counts=todo_ctx.team_counts,
            now=now,
        ),
        "needs": needs_you(
            todos,
            staff=staff,
            now=now,
            started=now >= todo_ctx.event_start,
            read_only=tournament.is_archived,
            wizard_line=wizard_line,
            said_above=said_above,
        ),
    }
    if phase == "live":
        ctx["day_view"] = day_view(tournament, requested=request.GET.get("day", ""), now=now)
    elif phase == "upcoming":
        open_todos = [item for item in todos if item.state == "open" and item.ready]
        ctx["weeks_view"] = weeks_view(
            tournament, staff=staff, leagues=leagues, todos=open_todos, now=now
        )
    else:
        ctx["digest"] = digest(tournament)
        ctx["podiums"] = podiums(leagues)
    return ctx
