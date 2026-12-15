"""What holds a location, a team or a person in a span: scheduled matches and Rescue runs (#553).

The one busy check every clash check reads (#701): moving a match (``soccer.schedule.occupancy``
builds auto-place's and the hand edit's occupancy from it), moving a run (the run's location,
team and judges), and saving or placing a calendar item (the item's locations, teams and seated
people). The league rules on top (rest, maps, judge lines, how loud each warning is) stay with
each check. Calendar items themselves are read by ``core.team_events.service``
(``field_event_spans``, ``seats_overlapping``).
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Prefetch, Q

#: No match or run is longer than a day: a cheap lower bound before the exact length check.
_DAY = datetime.timedelta(days=1)


@dataclass(frozen=True)
class Hold:
    """A match or run in the way: ``kind`` "match" or "run", ``label`` "M12" or
    "run 12 (Team A)", the location it is on, its teams and the people on it (accounts and
    referees)."""

    kind: str
    pk: int
    start: datetime.datetime
    end: datetime.datetime
    label: str
    location_id: int | None
    team_ids: frozenset[int]
    user_ids: frozenset[int]
    referee_ids: frozenset[int]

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
    from soccer.models import Match, MatchReferee
    from soccer.schedule.timing import effective_match_duration

    locations, teams = set(location_ids), set(team_ids)
    users, referees = set(user_ids), set(referee_ids)
    if not (everything or locations or teams or users or referees):
        return []
    out = []

    def window(qs, column):
        if end is not None:
            qs = qs.filter(**{f"{column}__lt": end})
        if start is not None:
            qs = qs.filter(**{f"{column}__gt": start - _DAY})
        return qs

    matches = holding_matches(
        window(
            Match.objects.filter(
                stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
            ),
            "scheduled_start",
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
    matches = matches.select_related(
        "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
    ).prefetch_related(
        Prefetch(
            "match_referees",
            queryset=MatchReferee.objects.select_related("referee__person"),
            to_attr="holding_referees",
        )
    )
    for match in matches:
        finish = match.scheduled_start + effective_match_duration(match)
        if start is not None and finish <= start:
            continue
        rows = [row.referee for row in match.holding_referees]
        out.append(
            Hold(
                kind="match",
                pk=match.pk,
                start=match.scheduled_start,
                end=finish,
                label=match.code,
                location_id=match.field_id,
                team_ids=frozenset(t for t in (match.home_team_id, match.away_team_id) if t),
                user_ids=frozenset(r.person.user_id for r in rows if r.person.user_id),
                referee_ids=frozenset(r.pk for r in rows),
            )
        )
    runs = window(
        RescueRun.objects.filter(stage__league__tournament=tournament, start_time__isnull=False),
        "start_time",
    ).exclude(pk__in=list(exclude_runs))
    if not everything:
        runs = runs.filter(
            Q(field_id__in=locations) | Q(team_id__in=teams) | Q(people__user_id__in=users)
        ).distinct()
    runs = runs.select_related("team", "map", "round").prefetch_related("people")
    for run in runs:
        finish = run.start_time + run.length
        if start is not None and finish <= start:
            continue
        team = run.team.name if run.team_id else "no team"
        out.append(
            Hold(
                kind="run",
                pk=run.pk,
                start=run.start_time,
                end=finish,
                label=f"run {run.pk} ({team})",
                location_id=run.field_id,
                team_ids=frozenset([run.team_id] if run.team_id else ()),
                user_ids=frozenset(seat.user_id for seat in run.people.all()),
                referee_ids=frozenset(),
            )
        )
    return out
