"""Referee conflicts of interest that stand after a change (D-V1-14).

A conflict is *derived* (see :mod:`soccer.referees.conflicts`): a team moved into a match, an
organization or region edit, a switched-on rule. Hosts who knowingly assign a conflicted
referee confirm it (``assign_referee(confirm_conflict=True)``), and that is not a new
conflict; a referee who added themselves by opening the match in the app (D-W-3) is flagged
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

from core.models import PendingToast, TournamentMembership
from core.people.league_limits import held_in_league
from core.people.service import held_permissions
from core.roles import ROLES, Cap, Sport
from soccer.models import Match, MatchReferee
from soccer.models.referee import conflict_of_interest_label
from soccer.referees.assignments import CONFLICT_OVERRIDE_EVENT, conflicted_assignments


@dataclass(frozen=True)
class OpenConflict:
    row: MatchReferee
    match: Match
    label: str

    @property
    def referee(self):
        return self.row.referee

    @property
    def key(self) -> str:
        return f"{self.match.pk}:{self.row.referee_id}"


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
    # A referee who opened the match in the app added themselves (D-W-3): nobody confirmed it.
    return {int(pk) for pk, data in entries if not data.get("opened_in_app")}


def open_conflicts(*, tournament_id=None, referee=None) -> list[OpenConflict]:
    """Upcoming assignments that conflict now and were not confirmed on assignment."""
    found = conflicted_assignments(
        tournament_id=tournament_id if referee is None else None, referee=referee
    )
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
        for c in open_conflicts(referee=referee)
        if match_ids is None or c.match.pk in match_ids
    ]


def referee_managers(tournament, league=None):
    """Active hosts and users with the Soccer referee-management capability: in ``league`` when
    given, else in every soccer league (a league organizer limited to some leagues is left out)."""
    from core.models import User

    roles = [
        key
        for key, role in ROLES.items()
        if role.sport == Sport.SOCCER and Cap.REFEREES_MANAGE in role.caps
    ]
    host_ids = TournamentMembership.objects.filter(
        tournament=tournament, role=TournamentMembership.Role.HOST
    ).values_list("user_id", flat=True)
    if league is None:
        grants = held_permissions(person__tournament=tournament, limited=False)
    else:
        grants = held_in_league(league)
    grant_ids = grants.filter(role__permission__in=roles).values_list("person__user_id", flat=True)
    return User.objects.filter(is_active=True, pk__in=[*host_ids, *grant_ids])


def toast_text(conflict: OpenConflict) -> str:
    return (
        f"Referee conflict: {conflict.referee} has a {conflict.label} in match "
        f"{conflict.match.code}. Change the referee assignment."
    )


def notify_new_conflicts(tournament) -> int:
    """Toast the referee managers of each open conflict's league about it, unless they were
    told already.

    Idempotent: the same text is never sent to the same person twice. Returns the number of
    toasts created. Call it after a change that can create conflicts.
    """
    conflicts = open_conflicts(tournament_id=tournament.pk)
    if not conflicts:
        return 0
    by_league: dict = {}
    for conflict in conflicts:
        by_league.setdefault(conflict.match.stage.league, set()).add(toast_text(conflict))
    wanted = {
        (user.pk, text): user
        for league, texts in by_league.items()
        for user in referee_managers(tournament, league)
        for text in texts
    }
    seen = set(
        PendingToast.objects.filter(
            recipient_id__in={pk for pk, _text in wanted},
            text__in={text for _pk, text in wanted},
        ).values_list("recipient_id", "text")
    )
    new = [
        PendingToast(recipient=user, level=PendingToast.Level.WARNING, text=text)
        for (pk, text), user in sorted(wanted.items(), key=lambda item: item[0])
        if (pk, text) not in seen
    ]
    PendingToast.objects.bulk_create(new)
    return len(new)


def plan_conflict_alerts(now=None) -> int:
    """The notifier pass's planner: the same toasts, for changes made anywhere else."""
    from core.models import Tournament

    sent = 0
    for tournament in Tournament.objects.filter(is_archived=False):
        sent += notify_new_conflicts(tournament)
    return sent


def preview_conflict_alerts(now=None):
    """The dry run's view of :func:`plan_conflict_alerts`: toasts only, so no mail."""
    return [], ""


def register() -> None:
    from core.notifications.passes import register_planner

    register_planner(plan_conflict_alerts, preview=preview_conflict_alerts)
