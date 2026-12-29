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
from django.utils import translation
from django.utils.translation import gettext_lazy as _

from core.models import PendingToast, TournamentMembership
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


NOTICE = _(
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


def referee_managers(tournament):
    """Active hosts and users with the Soccer referee-management capability."""
    from core.models import User

    roles = [
        key
        for key, role in ROLES.items()
        if role.sport == Sport.SOCCER and Cap.REFEREES_MANAGE in role.caps
    ]
    host_ids = TournamentMembership.objects.filter(
        tournament=tournament, role=TournamentMembership.Role.HOST
    ).values_list("user_id", flat=True)
    grant_ids = held_permissions(
        person__tournament=tournament, role__permission__in=roles
    ).values_list("person__user_id", flat=True)
    return User.objects.filter(is_active=True, pk__in=[*host_ids, *grant_ids])


def toast_text(conflict: OpenConflict) -> str:
    """Stored, and compared with the stored ones, so always in English."""
    return (
        f"Referee conflict: {conflict.referee} has a "  # not translated
        f"{conflict.label} in match {conflict.match.code}. Change the referee assignment."
    )


def notify_new_conflicts(tournament) -> int:
    """Toast the referee managers about each open conflict they were not told about yet.

    Idempotent: the same text is never sent to the same person twice. Returns the number of
    toasts created. Call it after a change that can create conflicts.
    """
    with translation.override("en"):  # see ``toast_text``
        conflicts = open_conflicts(tournament_id=tournament.pk)
    if not conflicts:
        return 0
    recipients = list(referee_managers(tournament))
    texts = {toast_text(c) for c in conflicts}
    seen = set(
        PendingToast.objects.filter(recipient__in=recipients, text__in=texts).values_list(
            "recipient_id", "text"
        )
    )
    new = [
        PendingToast(recipient=user, level=PendingToast.Level.WARNING, text=text)
        for user in recipients
        for text in sorted(texts)
        if (user.pk, text) not in seen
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
