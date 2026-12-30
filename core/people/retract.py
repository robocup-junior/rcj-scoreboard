"""A volunteer retracts their application; the organizers delete it.

The volunteer asks (:func:`request_retraction`, with an optional reason) and may cancel the
request while it is pending (:func:`cancel_retraction`); nothing is deleted then. Deleting an
application is the organizers' alone (:func:`delete_application`), with or without a pending
request: the person record goes with everything attached to it, the seats they held that are
still to come are released, the account stays, and an :class:`ApplicationMarker` keeps the name,
e-mail, kind (retracted, did not show up), reason and date for this tournament's organizers.

Three rules decide whether an application may go, for the request and the deletion alike:

* :func:`retractable` lets only someone who applied, waiting, accepted or withdrawn: a person the
  organizers added or declined stays.
* :func:`helped` names the work already recorded under their name (a played match, a calendar
  item that has started, a check-in on site or a collected food voucher, a judged Rescue run
  with a result, a submitted review, an interview or inspection with a result, a result
  entered): the page hides the button and says why.
* Django's deletion collector, run over the person and their referee record, must reach only the
  models of :data:`DELETED_WITH_APPLICATION` and nothing it would protect (``PROTECT`` /
  ``RESTRICT``) or null out. ``core.OutboundEmail`` and ``core.VisaLetter`` are listed only to
  have their ``person`` link cleared (``SET_NULL``): the rows stay. A model nobody classified refuses the deletion, so
  a new table that points at a person can never be deleted (or crash the delete) unnoticed:
  ``core/tests/test_application_delete.py`` makes every such table pick a side.
"""

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.db.models.deletion import Collector, ProtectedError, RestrictedError
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop

from core.people.models import ApplicationMarker, Person
from core.people.visa_models import detach_letter

#: What the collector may reach when an application is deleted: their application (wishes, answers,
#: days, qualification values, the roles given), the review numbers they offered, their referee
#: record with its leagues and conflicts, the event seats of that record, their enquiries with
#: the messages, their Cvent registration case, and their accommodation request with its proof of
#: travel (the stored files go with the rows). Two stay and only lose their link to the person: their
#: volunteer mail in the outbox (``OutboundEmail``) and their visa letter (``VisaLetter``), a record
#: of the tournament that is kept under their name.
DELETED_WITH_APPLICATION = frozenset(
    {
        "core.Person",
        "core.RoleAssignment",
        "core.PersonAvailability",
        "core.ApplicationDecision",
        "core.PersonComment",
        "core.Enquiry",
        "core.EnquiryMessage",
        "core.PersonQualification",
        "documents.ReviewOffer",
        "soccer.Referee",
        "soccer.RefereeLeagueEligibility",
        "soccer.RefereeTeamConflict",
        "core.CalendarExportLink",
        "core.TeamEventReferee",
        "core.RegistrationCase",
        "core.AccommodationRequest",
        "core.ProofFile",
        "core.VisaLetter",
        "core.OutboundEmail",
        "core.NoShow",
    }
)

#: Tables that point at a person or a referee and that BLOCK the deletion: recorded work.
#: ``soccer.MatchReferee`` is the referee's seat on a match: seats on matches not played (a
#: cancelled one too) are released first, one on a played match stays and the collector refuses
#: (it is ``PROTECT``). A check-in on site and a collected food voucher are records of the
#: tournament: :func:`helped` refuses first, the collector would too.
BLOCKS_DELETION = frozenset({"soccer.MatchReferee", "core.Checkin", "core.VoucherIssue"})

LOCKED_LINE = gettext_noop(
    "You've already helped at this tournament, so your application can't be retracted. "
    "Ask the organizers to change it."
)


#: The statuses Retract application is shown for, and the only ones an application is deleted in: a
#: declined person keeps their record (the decline and the organizers' notes).
_RETRACTABLE = (
    Person.Status.APPLIED,
    Person.Status.WAITLISTED,
    Person.Status.APPROVED,
    Person.Status.WITHDRAWN,
)


#: The on-site records (``core.people.onsite``) among the work checks.
ONSITE_WORK = ("was checked in on site", "collected a food voucher")
CALENDAR_WORK = "ran a calendar item that has started"


class RetractRefused(Exception):
    """The application cannot go: not one that was sent, the person has already helped, or
    something unclassified points at them. The message says why."""


def _work_checks(*, planned=True):
    """Recorded work relative to a Person queryset, shared by the desk and deletion checks.
    ``planned``: a seat on a match or calendar item whose start has passed counts as well. For a
    no-show it does not: that they were planned is no sign that they came."""
    from core.people.onsite_models import Checkin, VoucherIssue
    from core.team_events.models import TeamEvent, TeamEventReferee, TeamEventUser
    from documents.models import Review
    from inspection.models import Inspection, InspectionCondition, Photo
    from interviews.models import InterviewScore
    from rescue.models import RescueRun, RunPerson
    from soccer.models import Match, MatchReferee

    person = OuterRef("pk")
    user = OuterRef("user_id")  # SQL equality matches nothing for a person without an account.
    tournament = OuterRef("tournament_id")
    started = timezone.now()
    live = ~Q(teamevent__status=TeamEvent.Status.CANCELLED) & Q(teamevent__starts_at__lte=started)
    checks = {
        # A match has no "running" status: one whose start has passed is under way or over.
        "refereed a match that has started or was played": Exists(
            MatchReferee.objects.filter(referee__person=person).filter(
                Q(match__status__in=Match.REPORTED_STATUSES)
                | (
                    Q(match__scheduled_start__lte=started)
                    & ~Q(match__status=Match.Status.CANCELLED)
                )
                if planned
                else Q(match__status__in=Match.REPORTED_STATUSES)
            )
        ),
        CALENDAR_WORK: Exists(TeamEventReferee.objects.filter(live, referee__person=person))
        | Exists(TeamEventUser.objects.filter(live, user=user, teamevent__tournament=tournament)),
        ONSITE_WORK[0]: Exists(Checkin.objects.filter(person=person)),
        ONSITE_WORK[1]: Exists(VoucherIssue.objects.filter(person=person)),
        "judged a Rescue run": Exists(
            RunPerson.objects.filter(
                user=user,
                run__stage__league__tournament=tournament,
                run__status__in=RescueRun.PLAYED_STATUSES,
            )
        ),
        "submitted a document review": Exists(
            Review.objects.filter(
                reviewer=user,
                submission__team__league__tournament=tournament,
                submitted_at__isnull=False,
            )
        ),
        "scored an interview": Exists(
            InterviewScore.objects.filter(
                interviewer=user,
                interview__league__tournament=tournament,
                submitted_at__isnull=False,
            )
        ),
        "held an inspection": Exists(
            Inspection.objects.filter(
                Q(inspected_by=user) | Q(cleared_by=user),
                robot__team__league__tournament=tournament,
            )
        )
        | Exists(
            InspectionCondition.objects.filter(
                met_by=user, inspection__robot__team__league__tournament=tournament
            )
        )
        | Exists(Photo.objects.filter(uploaded_by=user, tournament=tournament)),
        "entered a result": Exists(
            Match.objects.filter(reported_by=user, stage__league__tournament=tournament)
        ),
    }
    if not planned:
        del checks[CALENDAR_WORK]
    return checks


def helped(person, *, planned=True) -> list[str]:
    """What is recorded under ``person``'s name, as short phrases (empty: nothing yet);
    ``planned``: :func:`_work_checks`."""
    checks = _work_checks(planned=planned)
    flags = Person.objects.values_list(*checks.values()).get(pk=person.pk)
    return [reason for reason, recorded in zip(checks, flags, strict=True) if recorded]


def without_work(person_ids) -> set[int]:
    """Those of ``person_ids`` with no work recorded, a planned seat aside (:func:`helped`)."""
    if not person_ids:
        return set()
    idle = Person.objects.filter(pk__in=person_ids).filter(
        *(~check for check in _work_checks(planned=False).values())
    )
    return set(idle.values_list("pk", flat=True))


def retractable(person) -> bool:
    """Whose application may be retracted and deleted: someone who applied and is waiting,
    accepted or withdrawn. A person the organizers added (never applied) holds roles they gave, and a
    declined one the decline: both stay."""
    return person.status in _RETRACTABLE and person.applied_at is not None


def can_retract(person) -> bool:
    return not helped(person)


def retraction_recipients(person):
    """Who is told: the active hosts and the committees of the sports the person helped with
    (their disciplines, wishes and roles; a referee: soccer). Before they are accepted that is only
    the committee their application was sent to."""
    from core.models import TournamentMembership, User
    from core.people.applications import person_sports
    from core.people.group_sport import shown_sport
    from core.people.service import held_permissions
    from core.roles import ROLES

    sent = shown_sport(person)
    sports = person_sports(person) if sent is None else {sent}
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


def release_future_seats(person) -> None:
    """The seats ``person`` holds that are still to come: referee seats on matches not played
    (one on a cancelled match is deleted directly, the match being closed to changes),
    Rescue judge seats on runs that have not started, open document reviews, interview
    assignments without a submitted score and the user's seats on calendar items (a started one
    that counts as helping has already refused the deletion; the referee's own seats go with
    the record, in the collector)."""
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
        if seat.match.status == Match.Status.CANCELLED:
            MatchReferee.objects.filter(pk=seat.pk).delete()
            Match.objects.filter(pk=seat.match_id).update(version=F("version") + 1)
        else:
            remove_referee(seat.match, seat.pk)
    user = person.user
    if user is None:
        return
    RunPerson.objects.filter(
        user=user,
        run__stage__league__tournament=tournament,
        run__status__in=RescueRun.UNPLAYED_STATUSES,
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
    # ``field_updates`` is keyed by ``(field, value)``: the field's model is the one changed.
    models |= {field.model for field, _ in collector.field_updates}
    return {model._meta.label for model in models}


def retraction_refusal(person) -> str | None:
    """Why ``person`` (None: the caller has no application here) may not ask to retract, in
    the volunteer's words; None when they may."""
    if person is None:
        return gettext("You have no application here.")
    if not retractable(person):
        if person.status == Person.Status.DECLINED:
            return gettext("Your request was declined, so there is nothing to retract.")
        return gettext("The organizers added you, so only they change or remove you.")
    if helped(person):
        return gettext(LOCKED_LINE)
    return None


def request_retraction(person, reason: str) -> None:
    """Record ``person``'s request to retract their application, with ``reason`` (may be
    blank). Raises :class:`RetractRefused` with :func:`retraction_refusal` when they may not ask.
    Nothing is deleted: the organizers do that (:func:`delete_application`)."""
    if refusal := retraction_refusal(person):
        raise RetractRefused(refusal)
    person.retraction_requested_at = timezone.now()
    person.retraction_reason = reason.strip()
    person.save(update_fields=["retraction_requested_at", "retraction_reason"])


def cancel_retraction(person) -> bool:
    """Drop the pending request; the application stays as it is. Returns whether one
    was pending."""
    if person.retraction_requested_at is None:
        return False
    person.retraction_requested_at, person.retraction_reason = None, ""
    person.save(update_fields=["retraction_requested_at", "retraction_reason"])
    return True


def clear_retraction_on_decline(person) -> list[str]:
    """A declined application has nothing left to retract: a pending request goes with the
    decline (``core.people.service.set_status``). Returns the fields to save with it."""
    if person.status != Person.Status.DECLINED:
        return []
    person.retraction_requested_at, person.retraction_reason = None, ""
    return ["retraction_requested_at", "retraction_reason"]


def application_email(person) -> str:
    """The e-mail an application is known by, as markers store it: the person's, else their
    account's, stripped and lowercased ("" when neither)."""
    email = person.email or (person.user.email if person.user_id else "")
    return email.strip().lower()


def markers_by_email(tournament, emails) -> dict[str, list[ApplicationMarker]]:
    """The markers of ``tournament`` for ``emails`` (each an :func:`application_email`), newest
    first, by e-mail. Only this tournament's: other tournaments never see them (#602)."""
    wanted = {email for email in emails if email}
    found: dict[str, list[ApplicationMarker]] = {}
    if not wanted:
        return found
    for marker in ApplicationMarker.objects.filter(tournament=tournament, email__in=wanted):
        found.setdefault(marker.email, []).append(marker)
    return found


@transaction.atomic
def delete_application(person, *, kind: str, reason: str, by) -> ApplicationMarker:
    """Delete ``person`` and everything attached, after releasing their future seats, and record
    an :class:`ApplicationMarker` of ``kind`` with ``reason``, recorded ``by`` an organizer.
    Raises :class:`RetractRefused` (nothing changed) when the application is not
    :func:`retractable`, they have helped or the deletion would reach a model outside
    :data:`DELETED_WITH_APPLICATION`; the message is the organizer's. The caller holds the
    tournament lock."""
    from core.people.approvers import leave_loc
    from soccer.models import Referee
    from soccer.referees.assignments import AssignmentError

    name = person.full_name
    if refusal := deletion_refusal(person):
        raise RetractRefused(refusal)
    try:
        release_future_seats(person)
    except AssignmentError as exc:  # a match that refuses the change: say so, never a 500
        raise RetractRefused(str(exc)) from exc
    detach_letter(person)
    referees = list(Referee.objects.filter(person=person))
    collector = Collector(using=person._state.db)
    try:
        if referees:
            collector.collect(referees)
        collector.collect([person])  # a RESTRICT on the referee is met: it is collected too
    except (ProtectedError, RestrictedError) as exc:
        raise RetractRefused(helped_line(name, [])) from exc
    if extra := _labels(collector) - DELETED_WITH_APPLICATION:
        raise RetractRefused(f"{helped_line(name, [])} ({', '.join(sorted(extra))})")
    marker = ApplicationMarker.objects.create(
        tournament=person.tournament,
        first_name=person.first_name,
        last_name=person.last_name,
        email=application_email(person),
        kind=kind,
        reason=reason.strip(),
        recorded_by=by,
    )
    leave_loc(person)
    # The collector deletes in an order that satisfies the constraints; the Person's own delete
    # signals (reviewer rows follow their role) fire with it.
    collector.delete()
    return marker


def deletion_refusal(person) -> str | None:
    """Why an organizer may not delete ``person``'s application (None: they may)."""
    if not retractable(person):
        return (
            f"{person.full_name} did not apply or was declined: only an application that is "
            "waiting, accepted or withdrawn can be deleted here."
        )
    if work := helped(person):
        return helped_line(person.full_name, work)
    return None


def helped_line(name: str, work: list[str]) -> str:
    done = f" ({'; '.join(work)})" if work else ""
    return (
        f"{name} has already helped at this tournament{done}, so their application can't be "
        "deleted. Change their roles on their page instead."
    )
