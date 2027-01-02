"""What holds a location, a team or a person in a span: scheduled matches and Rescue runs (#553).

The one busy check every clash check reads (#701): moving a match (``soccer.schedule.occupancy``
builds auto-place's and the hand edit's occupancy from it), moving a run (the run's location,
team and judges), and saving or placing a calendar item (the item's locations, teams and seated
people). The league rules on top (rest, maps, judge lines, how loud each warning is) stay with
each check. Calendar items themselves are read by ``core.team_events.service``
(``field_event_spans``, ``BlockingEvents``).
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import (
    DateTimeField,
    DurationField,
    ExpressionWrapper,
    F,
    IntegerField,
    Prefetch,
    Q,
    Value,
)
from django.db.models.functions import Cast
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class Hold:
    """A match or run in the way: ``kind`` "match" or "run", ``label`` "M12" or
    "run 12 (Team A)", the location it is on, its teams and the people on it (accounts and
    referees). A run also says what it is called where its team is known (``short``, "run 12"),
    the name of its location (``place``) and its stage. A run that is only proposed has no pk."""

    kind: str
    pk: int | None
    start: datetime.datetime
    end: datetime.datetime
    label: str
    location_id: int | None
    team_ids: frozenset[int]
    user_ids: frozenset[int]
    referee_ids: frozenset[int]
    short: str = ""
    place: str = ""
    stage_id: int | None = None

    def clashes(self, start, end) -> bool:
        return self.start < end and start < self.end


def holding_matches(matches):
    """``matches`` (a ``Match`` queryset) without the ones that hold nothing: a cancelled or
    withdrawn match keeps no location, team or person busy. ``holds``, the auto-place preload,
    the shift preview and the schedule scan all read the rule here."""
    from soccer.models import Match

    return matches.exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])


def holds(
    tournament,
    start=None,
    end=None,
    *,
    location_ids: Iterable[int] = (),
    team_ids: Iterable[int] = (),
    user_ids: Iterable[int] = (),
    referee_ids: Iterable[int] = (),
    everything: bool = False,
    exclude_matches: Iterable[int] = (),
    exclude_runs: Iterable[int] = (),
) -> list[Hold]:
    """Scheduled matches and runs of ``tournament`` overlapping ``[start, end)`` (``None``:
    open) that are on one of ``location_ids``, play one of ``team_ids`` or have one of
    ``user_ids`` / ``referee_ids`` on them; ``everything``: all of them. A referee with an
    account counts for that account too. Matches come first, each kind in its model's order."""
    from rescue.models import RescueRun
    from rescue.rules.service import time_limit
    from soccer.models import Match, MatchReferee
    from soccer.schedule.timing import match_finish_expression

    locations, teams = set(location_ids), set(team_ids)
    users, referees = set(user_ids), set(referee_ids)
    if not (everything or locations or teams or users or referees):
        return []
    out = []

    def window(qs, column, finish):
        """Rows starting before ``end`` and finishing after ``start``, by their exact length."""
        qs = qs.annotate(finish=finish)
        if end is not None:
            qs = qs.filter(**{f"{column}__lt": end})
        if start is not None:
            qs = qs.filter(finish__gt=start)
        return qs

    matches = holding_matches(
        window(
            Match.objects.filter(
                stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
            ),
            "scheduled_start",
            match_finish_expression(),
        )
    ).exclude(pk__in=list(exclude_matches))
    if not everything:
        matches = matches.filter(
            Q(field_id__in=locations)
            | Q(home_team_id__in=teams)
            | Q(away_team_id__in=teams)
            | Q(match_referees__referee_id__in=referees)
            | Q(match_referees__referee__person__user_id__in=users)
        ).distinct()
    matches = matches.prefetch_related(
        Prefetch(
            "match_referees",
            queryset=MatchReferee.objects.select_related("referee__person"),
            to_attr="holding_referees",
        )
    )
    for match in matches:
        rows = [row.referee for row in match.holding_referees]
        out.append(
            Hold(
                kind="match",
                pk=match.pk,
                start=match.scheduled_start,
                end=match.finish,
                label=match.code,
                location_id=match.field_id,
                team_ids=frozenset(t for t in (match.home_team_id, match.away_team_id) if t),
                user_ids=frozenset(r.person.user_id for r in rows if r.person.user_id),
                referee_ids=frozenset(r.pk for r in rows),
            )
        )
    runs = RescueRun.objects.filter(
        stage__league__tournament=tournament, start_time__isnull=False
    ).exclude(pk__in=list(exclude_runs))
    if end is not None:
        runs = runs.filter(start_time__lt=end)
    if start is not None:
        # A run with a round ends at its slot's end, which SQL knows; a run with none ends by its
        # stage's rules (a JSON graph), so those are kept and checked below.
        slot = ExpressionWrapper(
            Cast("round__slot_minutes", IntegerField()) * Value(datetime.timedelta(minutes=1)),
            output_field=DurationField(),
        )
        runs = runs.annotate(
            slot_end=ExpressionWrapper(F("start_time") + slot, output_field=DateTimeField())
        )
        runs = runs.filter(Q(round__isnull=True) | Q(slot_end__gt=start))
    if not everything:
        runs = runs.filter(
            Q(field_id__in=locations) | Q(team_id__in=teams) | Q(people__user_id__in=users)
        ).distinct()
    # A run's length comes from its round or its stage's rule set (a JSON graph), so its end is
    # worked out here, once per stage, not in SQL.
    runs = runs.select_related("team", "round", "field").prefetch_related("people")
    limits: dict[int, int | None] = {}
    for run in runs:
        if run.stage_id not in limits:
            limits[run.stage_id] = time_limit(run.stage_id)
        run_end = run.start_time + run.length_with(limits[run.stage_id])
        if start is not None and run_end <= start:
            continue
        team = run.team.name if run.team_id else _("no team")
        out.append(
            Hold(
                kind="run",
                pk=run.pk,
                start=run.start_time,
                end=run_end,
                # Lazy: a warning's text is also stored in the Activity log, in English.
                label=format_lazy(_("run {run} ({team})"), run=run.reference, team=team),
                location_id=run.field_id,
                team_ids=frozenset([run.team_id] if run.team_id else ()),
                user_ids=frozenset(seat.user_id for seat in run.people.all()),
                referee_ids=frozenset(),
                short=format_lazy(_("run {run}"), run=run.reference),
                place=run.field.name if run.field_id else "",
                stage_id=run.stage_id,
            )
        )
    return out
