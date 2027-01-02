"""The to-do item of a league whose robots are inspected before each match or run: how many
robots still need that inspection before their next one. ``core.setup.todo`` calls this beside
the sport's own provider, as it does for documents and interviews.
"""

from __future__ import annotations

from urllib.parse import urlencode

from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.models import League
from core.roles import Cap
from core.setup.todo import PHASE_STAGES, TodoContext, TodoItem
from core.web.saved_filters import ONCE_PARAM
from inspection.models import InspectionPoint, LeagueInspection
from inspection.sports import hooks_for
from inspection.status import Row, rows


def load(ctx: TodoContext) -> dict[int, list[Row]]:
    """``{league_id: [Row, ...]}``: the "before each" rows of the context's leagues with a robot
    not yet inspected for the team's next match or run. Only the leagues with such a point are
    judged, and not those that ignore a missing inspection: one query when there are none."""
    asking = set(
        InspectionPoint.objects.filter(
            league__in=ctx.leagues,
            active=True,
            moment=InspectionPoint.Moment.BEFORE_EACH,
            league__inspection_setup__isnull=False,
        )
        .exclude(league__inspection_setup__on_missing=LeagueInspection.OnMissing.IGNORE)
        .values_list("league_id", flat=True)
    )
    leagues = [league for league in ctx.leagues if league.pk in asking]
    out: dict[int, list[Row]] = {}
    if not leagues:
        return out
    judged = rows(ctx.tournament, leagues, now=ctx.now)
    # Kept for the dashboard's ring, which shows these leagues too.
    ctx.data["inspection_rows"] = asking, judged
    for row in judged:
        if row.need:
            out.setdefault(row.league.pk, []).append(row)
    return out


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    found = ctx.data.get("inspection", {}).get(league.pk)
    if not found:
        return []
    # One row per point: a robot under two "before each" points is waiting once, since one
    # inspection for the occasion counts for every such point.
    waiting = {
        (row.team.pk, cell.number, row.next_occasion.key)
        for row in found
        for cell in row.robots
        if cell.status == "missing"
    }
    starts = [row.next_occasion.starts_at for row in found if row.next_occasion.starts_at]
    noun = hooks_for(league.league_type).noun
    count = len(waiting)
    if noun == "run":
        title = ngettext(
            "%(count)s robot needs an inspection before their next run",
            "%(count)s robots need an inspection before their next run",
            count,
        )
        hint = _("Inspect them on the Inspections tab, for their next run.")
    else:
        title = ngettext(
            "%(count)s robot needs an inspection before their next match",
            "%(count)s robots need an inspection before their next match",
            count,
        )
        hint = _("Inspect them on the Inspections tab, for their next match.")
    return [
        ctx.item(
            key=f"league:{league.pk}:inspection_due",
            league=league,
            stage=None,
            phase=PHASE_STAGES,
            title=title % {"count": count},
            hint=hint,
            url=reverse("inspection:hub", kwargs={"slug": ctx.tournament.slug})
            + "?"
            # For this visit only: never saved over the hub's own filter.
            + urlencode({"sport": league.league_type, "league": league.pk, ONCE_PARAM: 1}),
            cap=Cap.INSPECTION_RECORD,
            required=True,
            due=min(starts, default=None),
            done=False,
            step="inspection_due",
            covers=tuple(
                f"league:{league.pk}:inspection_due:{team}:{number}:{occasion}"
                for team, number, occasion in sorted(waiting)
            ),
            during_event=True,
        )
    ]
