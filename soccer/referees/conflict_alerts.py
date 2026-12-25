"""Referee conflicts of interest that stand after a change.

A conflict is *derived* (see :mod:`soccer.referees.conflicts`): a team moved into a match, an
organization or region edit, a switched-on rule. Hosts who knowingly assign a conflicted
referee confirm it (``assign_referee(confirm_conflict=True)``), and that is not a new
conflict; a referee who added themselves by opening the match in the app is flagged
and stays open. Every other upcoming assignment that conflicts now is *open*:

- the to-do list shows it to the people who can change referee assignments
  (:mod:`soccer.todo`);
- they get a toast once per referee and match (:func:`notify_new_conflicts`);
- the referee sees a notice on their own match list (:func:`referee_notices`).
"""

from __future__ import annotations

from dataclasses import dataclass

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from core.models import PendingToast
from core.people.managers import managers
from core.roles import Cap, Sport
from core.web.toasts import toast
from soccer.models import Match, MatchReferee
from soccer.referees.assignments import CONFLICT_OVERRIDE_EVENT, conflicted_assignments
from soccer.referees.conflicts import conflict_of_interest_label


@dataclass(frozen=True)
class OpenConflict:
    row: MatchReferee
    match: Match
    label: str

    @property
    def referee(self):
        return self.row.referee


NOTICE = (
    "A conflict was detected for match {code}. Please contact the organizers "
    "or swap with someone who has no conflict."
)


def _confirmed(rows) -> set[int]:
    """Assignment ids a host confirmed as a conflict when making them."""
    if not rows:
        return set()
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(MatchReferee),
        object_pk__in=[str(row.pk) for row in rows],
        action=LogEntry.Action.CREATE,
        additional_data__event=CONFLICT_OVERRIDE_EVENT,
        additional_data__has_key="conflict",  # only a confirmed conflict carries its label
    ).values_list("object_pk", "additional_data")
    # A referee who opened the match in the app added themselves: nobody confirmed it.
    return {int(pk) for pk, data in entries if not data.get("opened_in_app")}


def open_conflicts(target) -> list[OpenConflict]:
    """Upcoming assignments of ``target`` (a tournament or a referee) that conflict now and were
    not confirmed on assignment."""
    found = conflicted_assignments(target)
    confirmed = _confirmed([row for row, _m, _h in found.values()])
    return [
        OpenConflict(row, match, conflict_of_interest_label(match, hit))
        for row, match, hit in found.values()
        if row.pk not in confirmed
    ]


def referee_notices(referee, match_ids=None) -> list[str]:
    """The notices for the referee's own match list; only for ``match_ids`` (the matches the
    list shows) when given."""
    return [
        NOTICE.format(code=c.match.code)
        for c in open_conflicts(referee)
        if match_ids is None or c.match.pk in match_ids
    ]


def toast_text(conflict: OpenConflict) -> str:
    return (
        f"Referee conflict: {conflict.referee} has a {conflict.label} in match "
        f"{conflict.match.code}. Change the referee assignment."
    )


def notify_new_conflicts(tournament) -> None:
    """Toast the referee managers about each open conflict they were not told about yet. Call it
    after a change that can create conflicts."""
    conflicts = open_conflicts(tournament)
    if conflicts:
        toast(
            managers(tournament, Cap.REFEREES_MANAGE, Sport.SOCCER),
            *sorted({toast_text(c) for c in conflicts}),
            level=PendingToast.Level.WARNING,
            once="ever",
        )
