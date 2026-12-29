"""How many past events a referee has worked (#382, D-REF-1).

Two sources: the events this person worked as a referee in our system (other tournaments,
found by their account; PLAYED matches only, so upcoming and cancelled ones do not count) and
the past events their person ticked as a volunteer. The suggestion is the larger of the two.
Neither is ever written over a number a host already entered: linking fills only a blank, and a
stored number that differs is asked about.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils.translation import gettext as _


@dataclass(frozen=True)
class PastEventCounts:
    system: int | None  # events worked as a referee in our system (None: no account)
    volunteer: int | None  # past events their person ticked (None: no account)

    @property
    def suggested(self) -> int | None:
        found = [n for n in (self.system, self.volunteer) if n is not None]
        return max(found) if found else None

    @property
    def hover(self) -> str:
        def shown(n):
            return _("unknown") if n is None else n

        worked = _("Worked in our system (played matches): %(n)s") % {"n": shown(self.system)}
        ticked = _("Volunteer ticked: %(n)s") % {"n": shown(self.volunteer)}
        return f"{worked} · {ticked}"


def counts_for(referee) -> PastEventCounts:
    """The two numbers for ``referee`` (None for a source that does not apply): both need the
    person's sign-in account, as before referees were people."""
    from soccer.models import Match, MatchReferee

    person = referee.person
    if person.user_id is None:
        return PastEventCounts(None, None)
    worked = (
        MatchReferee.objects.filter(
            referee__person__user_id=person.user_id, match__status=Match.Status.COMPLETED
        )
        .exclude(referee__tournament_id=referee.tournament_id)
        .values("referee__tournament_id")
        .distinct()
        .count()
    )
    return PastEventCounts(worked, person.experience.count())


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
