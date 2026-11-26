"""How many past events a referee has worked (#382, D-REF-1).

Two sources: the events this person worked as a referee in our system (other tournaments,
found by their account; PLAYED matches only, so upcoming and cancelled ones do not count) and the events their linked volunteer record ticked. The suggestion
is the larger of the two. Neither is ever written over a number a host already entered:
linking fills only a blank, and a stored number that differs is asked about.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Count


@dataclass(frozen=True)
class PastEventCounts:
    system: int | None  # events worked as a referee in our system (None: no account)
    volunteer: int | None  # events the linked volunteer ticked (None: no volunteer record)

    @property
    def suggested(self) -> int | None:
        found = [n for n in (self.system, self.volunteer) if n is not None]
        return max(found) if found else None

    @property
    def hover(self) -> str:
        def part(label, n):
            return f"{label}: {'unknown' if n is None else n}"

        return f"{part('Worked in our system (played matches)', self.system)} · {part('Volunteer ticked', self.volunteer)}"


def counts_for(referee) -> PastEventCounts:
    """The two numbers for ``referee`` (None for a source that does not apply)."""
    from core.volunteers.models import Volunteer
    from soccer.models import Match, MatchReferee

    if referee.user_id is None:
        return PastEventCounts(None, None)
    worked = (
        MatchReferee.objects.filter(
            referee__user_id=referee.user_id, match__status=Match.Status.COMPLETED
        )
        .exclude(referee__tournament_id=referee.tournament_id)
        .values("referee__tournament_id")
        .distinct()
        .count()
    )
    ticked = list(
        Volunteer.objects.filter(user_id=referee.user_id, tournament_id=referee.tournament_id)
        .annotate(n=Count("experience"))
        .values_list("n", flat=True)
    )
    return PastEventCounts(worked, max(ticked) if ticked else None)


def fill_if_blank(referee) -> bool:
    """Set a blank ``past_events`` to the suggestion (saved, so audited); True if it did."""
    if referee.past_events is not None:
        return False
    suggested = counts_for(referee).suggested
    if suggested is None:
        return False
    referee.past_events = suggested
    referee.save(update_fields=["past_events"])
    return True
