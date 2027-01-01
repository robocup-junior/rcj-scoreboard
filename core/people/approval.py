"""Where a volunteer application moves when someone decides it.

Nothing happens because time ran out. An organizer vets every application first. The steps besides
are switched on for each tournament (``core.people.approval_models.APPROVAL_STEPS``): the LOC vets
its own region in place of the organizers (``loc_decides``), a league committee accepts the
applications it is sent (``committees_accept``), and the acceptance email is a last step of its own
(``acceptance_email_step``). With that one, whoever accepts only *chooses* the application
(``Person.chosen_at``), and sending the email accepts it. :func:`plan` is the whole table
of steps as a pure function: it gives the next state of an application, or raises
:class:`Refused` with the reason for the decider. :func:`record` writes that state and its step
in the decision log, and refuses when the application changed since ``plan`` read it;
:func:`seen_state` is what a decide form saw, for the view to refuse a form older than the
application. :func:`decide` is the one way a decision is made: it records the move and, when the
move accepts, finishes the acceptance.

Three seats decide (:mod:`core.people.approvers` says who sits in which): an exec (an organizer)
takes every step. The league committee the application is with, and the LOC for its own region,
accept, ask the volunteer for more information, or hand the application back; the LOC also sends
it to a league committee. They turn nobody down and handle no waiting list. An organizer
moves someone off the waiting list, and the application then takes every step a new one does.
"""

import json
from dataclasses import dataclass, field, replace

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from core.activity.audit import audit_context
from core.models import PendingToast
from core.people.approval_models import APPROVAL_STEPS, ApplicationDecision
from core.people.group_sport import (
    GROUP_FIELDS,
    join_group_sport,
    leave_group,
    sport_of_group,
)
from core.people.models import REFEREE_WISH, Person, Role
from core.people.referee_answers import answered_leagues, keep_decided
from core.people.role_rules import role_warnings
from core.people.service import (
    ensure_referee,
    give_role,
    referee_role,
    set_status,
)
from core.people.updates import keep_application, snapshot

A = ApplicationDecision.Action
S = Person.Status

DECIDED = "This application is already decided."
STALE = "Someone else decided this application in the meantime. Look at it again."


class Refused(Exception):
    """A decision the table does not allow. The message is the decider's reason."""


class Rejected(Exception):
    """A person whose application was declined may not apply again."""


#: The seats that decide, as the log keeps them (``ApplicationDecision.side``).
EXEC, LEAGUE, LOC, VOLUNTEER = "exec", "league", "loc", "volunteer"
SEAT_NAMES = {
    EXEC: "Organizer",
    LEAGUE: "League committee",
    LOC: "LOC",
    VOLUNTEER: "Volunteer",
    # Steps of the two-side approval, in older logs.
    "local": "LOC",
    "international": "International committees",
}
#: What an open application waits for beside a decision; every other step clears all three.
MARKS = ("handed_back_at", "info_asked_at", "chosen_at")


#: The steps that leave a mark as it is: a question about an application that was handed back
#: leaves it with the organizers, passing an application on leaves its question open, and one that
#: was chosen stays so while the volunteer answers.
KEEPS = {
    "handed_back_at": (A.ASK, A.ANSWER),
    "info_asked_at": (A.LEAGUE, A.HAND_BACK),
    "chosen_at": (A.ASK, A.ANSWER),
}


def _state(person) -> tuple:
    return (person.status, *(getattr(person, name) for name in MARKS))


def _link(link) -> list:
    """The join link an application came through: its roles, which the pages show ("Asked
    for") and the role picker starts from, and its sports (``JoinLink.join_disciplines``, from
    ``seed_discipline`` for a link without roles), which an acceptance gives."""
    if link is None:
        return []
    return [link.pk, sorted(role.pk for role in link.roles.all()), link.join_disciplines]


def _sent(person) -> dict:
    """What ``person`` sent, JSON-safe: every part a re-send rewrites
    (``core.people.applications.record_application``), their
    request for a bed, their request to retract the application, and the join link as an organizer
    may edit it (:func:`_link`). Reads their bed request, days, custom qualification values,
    review offers and the link's roles, which the lists prefetch."""
    from core.people.accommodation import request_of  # both import this module
    from core.people.applications import DETAILS

    bed = request_of(person)
    return {
        **snapshot(person),
        "name": [person.first_name, person.last_name],
        "details": [getattr(person, name) for name in DETAILS],
        "referee": person.referee_answers or {},
        "join_link": _link(person.join_link),
        "retraction": str(person.retraction_requested_at or ""),
        "bed": [bed.nights, bed.note] if bed else None,
        "days": sorted(
            [row.starts_at.isoformat(), row.ends_at.isoformat()]
            for row in person.availability.all()
        ),
        "qualifications": sorted(
            [row.qualification_id, row.value] for row in person.qualification_values.all()
        ),
        "reviews": sorted([row.document_id, row.count] for row in person.review_offers.all()),
    }


def _digest(person) -> str:
    """Keyed with the secret key and the person, like the tokens of ``core.people.updates``: the
    token is on the pages of deciders who may not read the referee answers (the LOC, another
    sport's committee) and tells them nothing about them."""
    message = json.dumps([person.pk, _sent(person)], sort_keys=True, default=str)
    token = salted_hmac("core.people.approval.seen_state", message, algorithm="sha256")
    return token.hexdigest()[:16]


def seen_state(person, tournament) -> str:
    """What a decide form shows of ``person``'s application, as the ``seen`` token it posts: the
    approval steps of ``tournament``, the state (with the group picked), the last decision, when they applied, and a
    keyed digest of what they sent (:func:`_sent`). The decide view refuses a decision whose token
    no longer matches. Reads their decisions, which the lists prefetch."""
    status, *marks = _state(person)
    last = max((step.pk for step in person.application_decisions.all()), default="")
    return "|".join(
        (
            "".join(str(int(getattr(tournament, step))) for step in APPROVAL_STEPS),
            status,
            *(mark.isoformat() if mark else "" for mark in marks),
            str(last),
            f"{person.group_league_id or person.group_sport}{'general' if person.general_volunteer else ''}",
            person.applied_at.isoformat() if person.applied_at else "",
            _digest(person),
        )
    )


def changed_message(person) -> str:
    """Why a decision made on a page older than ``person``'s application did nothing."""
    return (
        f"The application from {person.full_name} changed while your page was open, so nothing "
        "was done. Look at it again."
    )


def rights_changed_message(person) -> str:
    """Why a decision did nothing when what the decider may do with ``person``'s application
    changed while their page was open: their seat, or the league the application is with."""
    return (
        f"What you may do with the application from {person.full_name} changed while your page "
        "was open, so nothing was done. Look at it again."
    )


def offer_changed_message(person) -> str:
    """Why a decision did nothing when a role it ticked is no longer offered to the decider."""
    return (
        f"A role you ticked for {person.full_name} is no longer one you can give, so nothing "
        "was done. Look at it again."
    )


@dataclass(frozen=True)
class Move:
    """The state an application moves to."""

    status: str
    seat: str  # the seat it is decided from
    action: str  # an ApplicationDecision.Action value
    was: tuple  # the state the move was planned from (:func:`record` checks it still holds)
    mark: str = ""  # the one of :data:`MARKS` the step sets


#: ``{action: (from, to, seats, mark)}``: the whole table. Nobody is put on the waiting list by
#: hand (``core.people.applications.record_application`` does it for who applies after the closing
#: date); moved off it, an application takes every step a new one does.
_DECIDERS = frozenset({EXEC, LEAGUE, LOC})
_ONLY_EXEC = frozenset({EXEC})
TABLE = {
    A.APPROVE: ({S.APPLIED}, S.APPROVED, _DECIDERS, ""),
    A.CHOOSE: ({S.APPLIED}, S.APPLIED, _DECIDERS, "chosen_at"),
    A.LEAGUE: ({S.APPLIED}, S.APPLIED, frozenset({EXEC, LOC}), ""),
    A.HAND_BACK: ({S.APPLIED}, S.APPLIED, frozenset({LEAGUE, LOC}), "handed_back_at"),
    A.ASK: ({S.APPLIED}, S.APPLIED, _DECIDERS, "info_asked_at"),
    A.ANSWER: ({S.APPLIED}, S.APPLIED, frozenset({VOLUNTEER}), ""),
    A.UNLIST: ({S.WAITLISTED}, S.APPLIED, _ONLY_EXEC, ""),
    A.VETO: ({S.APPLIED, S.WAITLISTED}, S.DECLINED, _ONLY_EXEC, ""),
    A.LIFT_VETO: ({S.DECLINED}, S.APPLIED, _ONLY_EXEC, ""),
    A.WITHDRAW: (
        {S.APPLIED, S.WAITLISTED, S.APPROVED},
        S.WITHDRAWN,
        frozenset({EXEC, VOLUNTEER}),
        "",
    ),
}
_NOT_YOURS = {
    A.VETO: "Only the organizers turn someone down. You can hand the application back to them.",
}


def plan(person, action, *, seat) -> Move:
    """The move ``action`` makes on ``person`` when decided from ``seat``
    (:func:`core.people.approvers.seat_for`; empty for someone who does not decide it)."""
    if action not in TABLE:
        raise Refused("Unknown decision.")
    before, after, seats, mark = TABLE[action]
    if seat not in seats:
        raise Refused(
            _NOT_YOURS.get(action, "Someone else decides this step.")
            if seat
            else "This application is not yours to decide."
        )
    if person.status not in before:
        raise Refused(DECIDED)
    if action == A.APPROVE and person.tournament.acceptance_email_step and not person.chosen_at:
        raise Refused("Accept the application first: the acceptance email is the last step.")
    if action == A.CHOOSE and not person.tournament.acceptance_email_step:
        raise Refused("One approval accepts at this tournament.")
    if action == A.LEAGUE and not person.tournament.committees_accept:
        raise Refused("The organizers accept volunteers themselves at this tournament.")
    if action == A.CHOOSE and person.chosen_at:
        raise Refused(DECIDED)
    if action == A.ANSWER and not person.info_asked_at:
        raise Refused("Nobody asked for more information.")
    return Move(after, seat, action, _state(person), mark)


def waitlist_steps(people) -> dict[int, ApplicationDecision]:
    """``{person id: step}`` for those of ``people`` whose application was on the waiting list
    when it was vetoed: their last step before the veto (and any earlier veto and lift), which
    put it there. Lifting the veto gives them that place again."""
    steps = ApplicationDecision.objects.filter(person__in=people).exclude(
        action__in=(A.VETO, A.LIFT_VETO)
    )
    last = {step.person_id: step for step in steps.order_by("created_at", "id")}
    return {pk: step for pk, step in last.items() if step.action == A.WAITLIST}


def record(person, move: Move, *, actor, warnings=(), note="") -> ApplicationDecision:
    """Save ``move`` on ``person`` and log it, returning the log row.

    The person's row is locked and read again first. If it is no longer in the state ``move``
    was planned from, someone else decided it in the meantime: the move is :class:`Refused` and
    nothing is written. The status goes through :func:`core.people.service.set_status` (reviewer
    rows follow; leaving Declined cancels the open rejection notice). Not accepting leaves its row
    as a pending notice. Reopening puts back on the waiting list who was there, with who put them
    there and when (:func:`waitlist_steps`); who reopened it is in the log.
    """
    with transaction.atomic():
        # No key update: a send under the notice lock inserts mail naming the person, and its
        # foreign key check (KEY SHARE) must not wait on this lock.
        current = Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        if _state(current) != move.was:
            raise Refused(STALE)
        by, since = actor, None
        if move.action == A.LIFT_VETO:
            listed = waitlist_steps([person]).get(person.pk)
            if listed:
                move = replace(move, status=S.WAITLISTED)
                by, since = listed.actor, listed.created_at
        set_status(person, move.status, by=by, decided_at=since)
        now = timezone.now()
        for name in MARKS:
            if name == move.mark:
                setattr(person, name, now)
            elif move.action not in KEEPS.get(name, ()):
                setattr(person, name, None)
        # Reopened after the committees' step was switched off: with the organizers, as no list of
        # theirs shows who is with a committee then.
        reopened = move.action == A.LIFT_VETO and not person.tournament.committees_accept
        if move.action == A.HAND_BACK or reopened:
            leave_group(person)
            person.save(update_fields=GROUP_FIELDS)
        person.save(update_fields=MARKS)
        return ApplicationDecision.objects.create(
            person=person,
            actor=actor,
            action=move.action,
            side=move.seat,
            note=note,
            warnings=list(warnings),
            notice_state=(ApplicationDecision.NoticeState.PENDING if move.action == A.VETO else ""),
        )


@dataclass(frozen=True)
class Outcome:
    """What :func:`decide` did: the step it logged and, when the step accepted the application,
    the roles newly given and whether the person is now a referee. ``warnings``: the role
    warnings the decider is shown (``core.people.role_rules.role_warnings``)."""

    decision: ApplicationDecision
    newly: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    referee: bool = False

    @property
    def person(self) -> Person:
        return self.decision.person

    @property
    def accepted(self) -> bool:
        return self.person.status == S.APPROVED


def decision_toast_text(tournament, status, *, referee=True) -> str:
    """The applicant's toast for a decision; their status page matches on it to consume it."""
    if status == S.APPROVED:
        role = "referee" if referee else "volunteer"
        return f"You are now a {role} at {tournament.name}."
    return f"Your request to volunteer at {tournament.name} was declined."


def decide(person, move: Move, *, actor, roles=(), sees_answers=False, note="") -> Outcome:
    """Make ``move`` (from :func:`plan`) on ``person`` as ``actor``. Every decision goes through
    here, in the caller's transaction, under the tournament lock; mail is the caller's.

    ``roles``: the roles picked with the approval, if any. ``sees_answers``: the decider reads
    referee answers (``core.people.referee_answers.may_see_answers``)."""
    # ``record`` refuses a move planned from a state that is gone, so it runs before anything
    # else is written: a double click or a second decider changes nothing.
    decision = record(person, move, actor=actor, note=note)
    if move.status != S.APPROVED:
        return Outcome(decision)
    newly, referee = _accept(
        person,
        roles,
        by=actor,
        sees_answers=sees_answers,
        reason="volunteer application approved",
    )
    warnings = role_warnings(person, newly)
    if warnings:
        decision.warnings = warnings
        decision.save(update_fields=["warnings"])
    return Outcome(decision, newly, warnings, referee)


def answer_question(person, *, by, note) -> None:
    """The volunteer (``by``) answers the question a decider asked, with ``note``: the application
    waits for the deciders again, and whoever asked is told."""
    decide(person, plan(person, A.ANSWER, seat=VOLUNTEER), actor=by, note=note)
    tell_asker(person, f"{person.full_name} answered your question.")  # not translated


def tell_asker(person, text) -> None:
    """Tell whoever asked ``person`` a question last. A changed form is no answer: the question
    stays open, as the change may have nothing to do with it."""
    asked = person.application_decisions.filter(action=A.ASK).order_by("-pk").first()
    if asked is not None and asked.actor_id:
        PendingToast.objects.create(
            recipient_id=asked.actor_id, level=PendingToast.Level.INFO, text=text
        )


def _accept(person, roles, *, by, sees_answers, reason) -> tuple[list[Role], bool]:
    """Finish the acceptance of ``person`` that :func:`record` just logged: their sports, the
    application as the decider saw it, the ``roles`` and the applicant's toast. Returns the roles
    newly given and whether they are now a referee."""
    tournament = person.tournament
    accept_sports(person, person.join_link.join_disciplines if person.join_link_id else ())
    # The decider saw the application as it is now: what changes later is "updated".
    keep_application(person)
    if sees_answers:
        # Only organizers and the Soccer committee read the referee answers: a Rescue or
        # OnStage committee's decision leaves those rows for them.
        keep_decided(person)
    with audit_context(additional_data={"reason": reason}):
        newly = give_picked_roles(person, roles, by=by)
    referee = (
        person.offers_to_referee and tournament.referees.filter(person=person, active=True).exists()
    )
    if person.user_id is not None:
        PendingToast.objects.create(
            recipient=person.user,
            level=PendingToast.Level.SUCCESS,
            text=decision_toast_text(tournament, S.APPROVED, referee=referee),
        )
    return newly, referee


def accept_sports(person, disciplines=()) -> None:
    """Set the sports an accepted ``person`` helps with. A person with no sport yet gets the one
    sport their application is for (``Person.wished_sports``) and ``disciplines`` (when there is
    exactly one); ``disciplines`` (a join link's) are added either way. Someone placed in a
    group helps with its sport first, General Volunteers with none (``core.people.groups``)."""
    if sport_of_group(person) or person.general_volunteer:
        join_group_sport(person)
        disciplines = [*person.discipline_list, *disciplines]
        person.set_disciplines(disciplines)
        person.save(update_fields=["league_type", "disciplines"])
        return
    current = person.discipline_list
    if not current:
        sports = person.wished_sports() | set(disciplines)
        current = [sports.pop()] if len(sports) == 1 else []
    person.set_disciplines([*current, *disciplines])
    person.save(update_fields=["league_type", "disciplines"])


def make_referee(person, leagues, wanted, *, by, actor) -> list:
    """Make ``person`` an active referee of ``leagues`` (wanting ``wanted``) who holds the
    tournament's referee role; returns ``[role]`` when the role was newly given (to be mailed
    once with the save's other roles). The leagues they answered on the application win (R32)."""
    if answered_leagues(person):
        leagues = wanted = None
    ensure_referee(person, leagues=leagues, wanted=wanted, actor=actor)
    role = referee_role(person.tournament)
    return [role] if give_role(person, role, by=by)[1] else []


def give_picked_roles(person, roles, *, by) -> list[Role]:
    """Give an accepted ``person`` the ``roles`` picked on their approval, granted by ``by``;
    returns those newly given. A deactivated account gets none."""
    if person.user_id is not None and not person.user.is_active:
        return []
    newly = []
    for role in roles:
        if role.is_referee and not role.league_id:
            # Every refereeing wish is a league they want (the ranks say no "can only"); a
            # Referee wish naming no league: every soccer league, as on Everyone.
            leagues = person.wish_leagues(REFEREE_WISH) or None
            newly += make_referee(person, leagues, leagues, by=by, actor=by)
        elif give_role(person, role, by=by)[1]:
            newly.append(role)
    return newly
