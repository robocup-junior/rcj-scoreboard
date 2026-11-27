"""What holds a location or a person in a span: scheduled matches and Rescue runs (#553).

The one busy check both directions share: moving a run asks it about the run's location and
judges, saving or placing a calendar item about the item's locations and seated people, and
auto-place about the locations it fills. Calendar items themselves are read by
``core.team_events.service`` (``field_event_spans``, ``seats_overlapping``).
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable
from dataclasses import dataclass

from django.db.models import Q

#: No match or run is longer than a day: a cheap lower bound before the exact length check.
_DAY = datetime.timedelta(days=1)


@dataclass(frozen=True)
class Hold:
    """A match or run in the way: ``kind`` "match" or "run", ``label`` "M12" or
    "run 12 (Team A)", the location it is on and the people on it (accounts and referees)."""

    kind: str
    pk: int
    start: datetime.datetime
    end: datetime.datetime
    label: str
    location_id: int | None
    user_ids: frozenset[int]
    referee_ids: frozenset[int]

    def clashes(self, start, end) -> bool:
        return self.start < end and start < self.end


def holds(
    tournament,
    start=None,
    end=None,
    *,
    location_ids: Iterable[int] = (),
    user_ids: Iterable[int] = (),
    referee_ids: Iterable[int] = (),
    exclude_runs: Iterable[int] = (),
) -> list[Hold]:
    """Scheduled matches and runs of ``tournament`` overlapping ``[start, end)`` (``None``:
    open) that are on one of ``location_ids`` or have one of ``user_ids`` / ``referee_ids`` on
    them. A referee with an account counts for that account too."""
    from rescue.models import RescueRun
    from soccer.models import Match
    from soccer.schedule.timing import effective_match_duration

    locations, users, referees = set(location_ids), set(user_ids), set(referee_ids)
    if not (locations or users or referees):
        return []
    out = []

    def window(qs, column):
        if end is not None:
            qs = qs.filter(**{f"{column}__lt": end})
        if start is not None:
            qs = qs.filter(**{f"{column}__gt": start - _DAY})
        return qs

    matches = (
        window(
            Match.objects.filter(
                stage__league__tournament=tournament, scheduled_start__isnull=False, is_bye=False
            ),
            "scheduled_start",
        )
        .filter(
            Q(field_id__in=locations)
            | Q(match_referees__referee_id__in=referees)
            | Q(match_referees__referee__person__user_id__in=users)
        )
        .distinct()
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        .prefetch_related("match_referees__referee__person")
    )
    for match in matches:
        finish = match.scheduled_start + effective_match_duration(match)
        if start is not None and finish <= start:
            continue
        rows = [row.referee for row in match.match_referees.all()]
        out.append(
            Hold(
                "match",
                match.pk,
                match.scheduled_start,
                finish,
                match.code,
                match.field_id,
                frozenset(r.person.user_id for r in rows if r.person.user_id),
                frozenset(r.pk for r in rows),
            )
        )
    runs = (
        window(
            RescueRun.objects.filter(
                stage__league__tournament=tournament, start_time__isnull=False
            ),
            "start_time",
        )
        .filter(Q(field_id__in=locations) | Q(people__user_id__in=users))
        .distinct()
        .exclude(status=RescueRun.Status.CANCELLED)
        .exclude(pk__in=list(exclude_runs))
        .select_related("team", "map", "round")
        .prefetch_related("people")
    )
    for run in runs:
        finish = run.start_time + run.length
        if start is not None and finish <= start:
            continue
        team = run.team.name if run.team_id else "no team"
        out.append(
            Hold(
                "run",
                run.pk,
                run.start_time,
                finish,
                f"run {run.pk} ({team})",
                run.field_id,
                frozenset(seat.user_id for seat in run.people.all()),
                frozenset(),
            )
        )
    return out
