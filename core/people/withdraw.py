"""A volunteer withdraws: their person record goes, with everything attached to it, and the
seats they held that are still to come are released. The account stays.

Two checks decide whether they may, and the second one is the one that counts on a POST:

* :func:`helped` names the work already recorded under their name (a played match, a judged
  Rescue run with a result, a submitted review, an interview or inspection with a result, a
  result entered): the page hides the button and says why.
* Django's deletion collector, run over the person and their referee record, must reach only the
  models of :data:`DELETED_ON_WITHDRAW` and nothing it would protect (``PROTECT`` / ``RESTRICT``)
  or null out. A model nobody classified refuses the withdrawal, so a new table that points at a
  person can never be deleted (or crash the delete) unnoticed: ``core/tests/test_withdraw.py``
  makes every such table pick a side.
"""

from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import Collector, ProtectedError, RestrictedError

#: What the collector may reach when a person withdraws: their application (wishes, answers,
#: days, the roles given), the review numbers they offered, their referee record with its
#: leagues and conflicts, and the event seats of that record.
DELETED_ON_WITHDRAW = frozenset(
    {
        "core.Person",
        "core.Person_experience",
        "core.RoleAssignment",
        "core.PersonAvailability",
        "documents.ReviewOffer",
        "soccer.Referee",
        "soccer.RefereeLeagueEligibility",
        "soccer.RefereeTeamConflict",
        "core.CalendarExportLink",
        "core.TeamEventReferee",
    }
)

#: Tables that point at a person or a referee and that BLOCK a withdrawal: recorded work.
#: ``soccer.MatchReferee`` is the referee's seat on a match: seats on matches still to play are
#: released first, one on a played match stays and the collector refuses (it is ``PROTECT``).
BLOCKS_WITHDRAWAL = frozenset({"soccer.MatchReferee"})

LOCKED_LINE = (
    "You've already helped at this tournament, so your application can't be withdrawn. "
    "Ask the organizers to change it."
)


class WithdrawRefused(Exception):
    """The person has already helped (or something unclassified points at them)."""


def helped(person) -> list[str]:
    """What is recorded under ``person``'s name, as short phrases (empty: nothing yet)."""
    from soccer.models import Match, MatchReferee

    found = []
    if MatchReferee.objects.filter(
        referee__person=person, match__status__in=Match.REPORTED_STATUSES
    ).exists():
        found.append("refereed a match that was played")
    user = person.user
    if user is None:
        return found
    tournament = person.tournament
    from documents.models import Review
    from inspection.models import Inspection, InspectionCondition, Photo
    from interviews.models import InterviewScore
    from rescue.models import RescueRun, RunPerson

    if RunPerson.objects.filter(
        user=user,
        run__stage__league__tournament=tournament,
        run__status__in=[
            RescueRun.Status.RUNNING,
            RescueRun.Status.SCORED,
            RescueRun.Status.SIGNED,
        ],
    ).exists():
        found.append("judged a Rescue run")
    if Review.objects.filter(
        reviewer=user,
        submission__team__league__tournament=tournament,
        submitted_at__isnull=False,
    ).exists():
        found.append("submitted a document review")
    if InterviewScore.objects.filter(
        interviewer=user,
        interview__league__tournament=tournament,
        submitted_at__isnull=False,
    ).exists():
        found.append("scored an interview")
    inspected = Inspection.objects.filter(
        Q(inspected_by=user) | Q(cleared_by=user), robot__team__league__tournament=tournament
    ).exists()
    if (
        inspected
        or InspectionCondition.objects.filter(
            met_by=user, inspection__robot__team__league__tournament=tournament
        ).exists()
        or Photo.objects.filter(uploaded_by=user, tournament=tournament).exists()
    ):
        found.append("held an inspection")
    if Match.objects.filter(reported_by=user, stage__league__tournament=tournament).exists():
        found.append("entered a result")
    return found


def can_withdraw(person) -> bool:
    return not helped(person)


def withdrawal_recipients(person):
    """Who is told: the active hosts and the committees of the sports the person helped with
    (their disciplines, wishes and roles; a referee: soccer)."""
    from core.models import TournamentMembership, User
    from core.people.service import held_permissions
    from core.roles import ROLES, Sport
    from soccer.models import Referee

    sports = set(person.discipline_list) | person.wished_sports()
    for assignment in person.assignments.select_related("role__league"):
        role = assignment.role
        sports.add(role.sport or (role.league.league_type if role.league_id else ""))
    if Referee.objects.filter(person=person).exists():
        sports.add(Sport.SOCCER.value)
    keys = [k for k, role in ROLES.items() if role.committee and role.sport in sports]
    tournament = person.tournament
    host_ids = TournamentMembership.objects.filter(
        tournament=tournament, role=TournamentMembership.Role.HOST
    ).values_list("user_id", flat=True)
    committee_ids = held_permissions(
        person__tournament=tournament, role__permission__in=keys
    ).values_list("person__user_id", flat=True)
    return User.objects.filter(is_active=True, pk__in=[*host_ids, *committee_ids]).exclude(
        pk=person.user_id
    )


def _release_future_seats(person) -> None:
    """The seats ``person`` holds that are still to come: referee seats on matches not played,
    Rescue judge seats on runs that have not started, open document reviews, interview
    assignments without a submitted score and event seats."""
    from core.team_events.models import TeamEventUser
    from documents.models import Review
    from interviews.models import InterviewAssignment, InterviewScore
    from rescue.models import RescueRun, RunPerson
    from soccer.models import Match, MatchReferee
    from soccer.referees.assignments import remove_referee

    tournament = person.tournament
    seats = MatchReferee.objects.filter(referee__person=person).exclude(
        match__status__in=Match.REPORTED_STATUSES
    )
    for seat in seats.select_related("match"):
        remove_referee(seat.match, seat.pk)
    user = person.user
    if user is None:
        return
    RunPerson.objects.filter(
        user=user,
        run__stage__league__tournament=tournament,
        run__status__in=[
            RescueRun.Status.PENDING,
            RescueRun.Status.READY,
            RescueRun.Status.CANCELLED,
        ],
    ).delete()
    Review.objects.filter(
        reviewer=user,
        submission__team__league__tournament=tournament,
        submitted_at__isnull=True,
    ).delete()
    InterviewScore.objects.filter(
        interviewer=user, interview__league__tournament=tournament, submitted_at__isnull=True
    ).delete()
    InterviewAssignment.objects.filter(
        interviewer=user, interview__league__tournament=tournament
    ).delete()
    TeamEventUser.objects.filter(user=user, teamevent__tournament=tournament).delete()


def _labels(collector) -> set[str]:
    """Every model the collector would delete or change (``SET_NULL`` and the like)."""
    models = set(collector.data)
    models |= {queryset.model for queryset in collector.fast_deletes}
    models |= {model for model, _ in collector.field_updates}
    return {model._meta.label for model in models}


@transaction.atomic
def withdraw(person) -> None:
    """Delete ``person`` and everything attached, after releasing their future seats. Raises
    :class:`WithdrawRefused` (nothing changed) when they have helped or the deletion would reach
    a model outside :data:`DELETED_ON_WITHDRAW`. The caller holds the tournament lock."""
    from soccer.models import Referee

    if helped(person):
        raise WithdrawRefused(LOCKED_LINE)
    _release_future_seats(person)
    referees = list(Referee.objects.filter(person=person))
    collector = Collector(using=person._state.db)
    try:
        if referees:
            collector.collect(referees)
        collector.collect([person])  # a RESTRICT on the referee is met: it is collected too
    except (ProtectedError, RestrictedError) as exc:
        raise WithdrawRefused(LOCKED_LINE) from exc
    if extra := _labels(collector) - DELETED_ON_WITHDRAW:
        raise WithdrawRefused(f"{LOCKED_LINE} ({', '.join(sorted(extra))})")
    # The collector deletes in an order that satisfies the constraints; the Person's own delete
    # signals (reviewer rows follow their role) fire with it.
    collector.delete()
