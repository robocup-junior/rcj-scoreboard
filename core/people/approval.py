"""Where a volunteer application moves when someone decides it (issue #686, shape 1).

:func:`plan` is the whole transition table as a pure function: it gives the next state of an
application, or raises :class:`Refused` with the reason for the decider. :func:`record` writes
that state and its step in the decision log, and refuses when the application changed since
``plan`` read it; :func:`seen_state` is what a decide form saw, for the view to refuse a form
older than the application, and :func:`step_name` the step its button names, for the view to
refuse a form whose step is no longer the one a decision takes. :func:`decide` is the one way
a decision is made: it records the move and, when the move accepts, finishes the acceptance.
Regular mode: one approval accepts.
International mode: an approval holds the application, with the roles its approver picked,
until another volunteer of the other side confirms or vetoes it; if neither does, the hold runs
out into that approval and its roles (:func:`expire_holds`). A hold is about the application as
it was approved: once the volunteer changes it, it waits for a new decision
(:func:`end_changed_hold`). An application nobody approved never runs out. A veto rejects it
until the side that vetoed lifts it; one that was on the waiting list then has its place there
again (:func:`waitlist_steps`).

Who holds which side is :mod:`core.people.approvers`; this module does not import it.
"""

import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from django.db import transaction
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, override

from core.activity.audit import audit_context
from core.models import PendingToast
from core.people.approval_models import ApplicationDecision, ApprovalMode, Side
from core.people.models import REFEREE_WISH, Person, Role
from core.people.referee_answers import answered_leagues, keep_decided, may_see_answers
from core.people.role_rules import role_warnings
from core.people.service import ensure_referee, give_role, referee_role, set_status
from core.people.updates import keep_application, snapshot
from core.scopes import staff_snapshot

A = ApplicationDecision.Action
S = Person.Status

DECIDED = gettext_lazy("This application is already decided.")
STALE = gettext_lazy("Someone else decided this application in the meantime. Look at it again.")


class Refused(Exception):
    """A decision the table does not allow. The message is the decider's reason."""


class Rejected(Exception):
    """A person whose application was declined may not apply again."""


def _state(person) -> tuple:
    return (person.status, person.held_side, person.vetoed_side, person.hold_until)


def _link(link) -> list:
    """The join link an application came through: its roles, which the pages show ("Asked
    for") and the role picker starts from, and its sports (``JoinLink.join_disciplines``, from
    ``seed_discipline`` for a link without roles), which an acceptance gives."""
    if link is None:
        return []
    return [link.pk, sorted(role.pk for role in link.roles.all()), link.join_disciplines]


def _sent(person) -> dict:
    """What ``person`` sent, JSON-safe: every part a re-send rewrites
    (``core.people.applications.record_application``; a held one keeps when they applied), their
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
    token is on the pages of deciders who may not read the referee answers (peers, approver
    groups, another sport's committee) and tells them nothing about them."""
    message = json.dumps([person.pk, _sent(person)], sort_keys=True, default=str)
    token = salted_hmac("core.people.approval.seen_state", message, algorithm="sha256")
    return token.hexdigest()[:16]


def seen_state(person, mode) -> str:
    """What a decide form shows of ``person``'s application, as the ``seen`` token it posts: the
    approval mode, the state (status, sides and the hold's end, which tells two holds apart),
    the last decision (which tells an application put back to Waiting from one that never left
    it), when they applied, and a keyed digest of what they sent (:func:`_sent`). The decide view
    refuses a decision whose token no longer matches: it would take a step the decider never
    saw, such as confirming a hold started while their dialog was open, or decide an
    application sent again since, with other wishes or through another join link, one whose
    join link was edited since or one its applicant asked to retract. Reads their decisions,
    which the lists prefetch."""
    status, held, vetoed, until = _state(person)
    last = max((step.pk for step in person.application_decisions.all()), default="")
    return "|".join(
        (
            mode,
            status,
            held,
            vetoed,
            until.isoformat() if until else "",
            str(last),
            person.applied_at.isoformat() if person.applied_at else "",
            _digest(person),
        )
    )


#: The ``decision`` value of the button that takes each step (:func:`step_name`).
STEP_NAMES = {
    A.PEER_APPROVE: "approve",
    A.CONFIRM: "confirm",
    A.VETO: "decline",
    A.LIFT_VETO: "lift",
    A.WAITLIST: "waitlist",
    A.UNLIST: "unlist",
}


def step_name(move) -> str:
    """The ``decision`` a button posts for the step ``move`` takes: ``approve`` when an approval
    accepts, ``hold`` when it starts a hold, ``confirm``, ``decline``, ``lift``, ``waitlist`` or
    ``unlist``. The decide view refuses a decision whose button named another step than the one it would take now."""
    if move.action == A.APPROVE:
        return "hold" if move.status == S.HELD else "approve"
    return STEP_NAMES[move.action]


def changed_message(person) -> str:
    """Why a decision made on a page older than ``person``'s application did nothing."""
    return _(
        "The application from %(name)s changed while your page was open, so nothing was done. "
        "Look at it again."
    ) % {"name": person.full_name}


def rights_changed_message(person) -> str:
    """Why a decision did nothing when what the decider may do with ``person``'s application
    changed while their page was open: an approver group, their roles or the peer switch."""
    return _(
        "What you may do with the application from %(name)s changed while your page was open "
        "(your approver group, your roles or peer approval), so nothing was done. Look at it "
        "again."
    ) % {"name": person.full_name}


def offer_changed_message(person) -> str:
    """Why a decision did nothing when a role it ticked is no longer offered to the decider."""
    return _(
        "A role you ticked for %(name)s is no longer one you can give, so nothing was done. "
        "Look at it again."
    ) % {"name": person.full_name}


@dataclass(frozen=True)
class Move:
    """The state an application moves to: its status, its two sides and the hold's end."""

    status: str
    held_side: str
    vetoed_side: str
    hold_until: datetime | None
    side: str  # the side of the step, "" in regular mode
    action: str  # an ApplicationDecision.Action value
    was: tuple  # the state the move was planned from (:func:`record` checks it still holds)


def _pick(pool) -> str:
    """The side to act for, the local one first; "" when the pool holds neither. ``pool`` holds
    side values (strings), not enum members: a TextChoices member does not hash as its value."""
    for side in (Side.LOCAL.value, Side.INTERNATIONAL.value):
        if side in pool:
            return side
    return ""


def plan(
    person,
    action,
    *,
    mode,
    sides=frozenset(),
    peer=False,
    same_user=False,
    now,
    hold_hours,
    runs_out=None,
) -> Move:
    """The move ``action`` makes on ``person``.

    ``sides``: the sides of the decider (:func:`core.people.approvers.approver_sides`); a decider
    with none is no approver. ``peer``: a volunteer who may only approve a Waiting application
    (never vetoes, lifts or confirms). ``same_user``: the decider's own approval holds the
    application (they may not confirm it). ``runs_out``: whether the hold check accepts a Held
    ``person`` once the hold has ended (a callable, asked only then; :func:`expiring_holds`).
    Without it a hold that has ended still takes a veto or confirmation.
    """
    held, vetoed = person.held_side, person.vetoed_side
    status = person.status
    international = mode == ApprovalMode.INTERNATIONAL
    was = _state(person)

    def to(status, held_side="", vetoed_side="", hold_until=None, *, side="", step=action):
        return Move(status, held_side, vetoed_side, hold_until, side, step, was)

    if action == A.HOLD_EXPIRED:
        if status != S.HELD or person.hold_until is None or now < person.hold_until:
            raise Refused(_("The hold has not run out yet."))
        return to(S.APPROVED)

    if peer:
        if action != A.PEER_APPROVE or status != S.APPLIED:
            raise Refused(_("Volunteers may only approve a waiting application."))
        return to(S.APPROVED)
    if action == A.PEER_APPROVE or not sides:
        raise Refused(_("Only the approvers can decide this application."))
    hold = now + timedelta(hours=hold_hours)

    # The next hold check accepts these roles. A late confirmation must not replace them.
    if (
        action in (A.APPROVE, A.VETO, A.WAITLIST)
        and status == S.HELD
        and person.hold_until is not None
        and now >= person.hold_until
        and runs_out is not None
        and runs_out()
    ):
        raise Refused(_("The hold has run out. The next hold check will accept the application."))

    if action == A.APPROVE:
        if status in (S.APPLIED, S.WAITLISTED):
            if not international:
                return to(S.APPROVED)
            side = _pick(sides)
            return to(S.HELD, side, hold_until=hold, side=side)
        if status != S.HELD:
            raise Refused(DECIDED)
        if not international:
            # Held from before the tournament left the international mode: one approval accepts.
            return to(S.APPROVED, step=A.CONFIRM)
        side = _pick(sides - {held})
        if not side:
            raise Refused(_("Only a volunteer of the other side can confirm it."))
        if same_user:
            raise Refused(_("The volunteer who approved it cannot confirm it."))
        return to(S.APPROVED, side=side, step=A.CONFIRM)

    if action == A.VETO:
        if status not in (S.APPLIED, S.HELD, S.WAITLISTED):
            raise Refused(DECIDED)
        side = _pick((sides - {held}) or sides) if international else ""
        return to(S.DECLINED, held, side, side=side)

    if action == A.WAITLIST:
        if status not in (S.APPLIED, S.HELD):
            raise Refused(DECIDED)
        # A hold ends here: from the list, an approval starts a new one.
        return to(S.WAITLISTED, side=_pick((sides - {held}) or sides) if international else "")

    if action == A.UNLIST:
        if status != S.WAITLISTED:
            raise Refused(_("Only an application on the waiting list can be put back to Waiting."))
        return to(S.APPLIED, side=_pick(sides) if international else "")

    if action == A.LIFT_VETO:
        if status != S.DECLINED:
            raise Refused(_("Only a declined application can have its veto lifted."))
        if international and vetoed and vetoed not in sides:
            raise Refused(_("Only the side that vetoed it can lift the veto."))
        if held:
            return to(S.HELD, held, hold_until=hold, side=vetoed)
        return to(S.APPLIED, side=vetoed)

    raise Refused(_("Unknown decision."))


def waitlist_steps(people) -> dict[int, ApplicationDecision]:
    """``{person id: step}`` for those of ``people`` whose application was on the waiting list
    when it was vetoed: their last step before the veto (and any earlier veto and lift), which
    put it there. Lifting the veto gives them that place again."""
    steps = ApplicationDecision.objects.filter(person__in=people).exclude(
        action__in=(A.VETO, A.LIFT_VETO)
    )
    last = {step.person_id: step for step in steps.order_by("created_at", "id")}
    return {pk: step for pk, step in last.items() if step.action == A.WAITLIST}


def record(person, move: Move, *, actor, warnings=(), roles=()) -> ApplicationDecision:
    """Save ``move`` on ``person`` and log it, returning the log row. ``roles``: those an
    approval that starts a hold gives if it runs out (:func:`expire_holds`).

    The person's row is locked and read again first. If it is no longer in the state ``move``
    was planned from, someone else decided it in the meantime: the move is :class:`Refused` and
    nothing is written, so of two people deciding at once only one succeeds. The status goes
    through :func:`core.people.service.set_status` (reviewer rows follow; leaving Declined
    cancels the open rejection notice). A veto leaves its row as a pending rejection notice. A
    lifted veto puts back on the waiting list who was there, with who put them there and when
    (:func:`waitlist_steps`); who lifted it is in the log.
    """
    with transaction.atomic():
        # No key update: a send under the notice lock inserts mail naming the person, and its
        # foreign key check (KEY SHARE) must not wait on this lock.
        current = Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        if _state(current) != move.was:
            raise Refused(STALE)
        by, since = actor, None
        if move.action == A.LIFT_VETO and move.status == S.APPLIED:
            listed = waitlist_steps([person]).get(person.pk)
            if listed:
                move = replace(move, status=S.WAITLISTED)
                by, since = listed.actor, listed.created_at
        set_status(
            person,
            move.status,
            by=by,
            held_side=move.held_side,
            vetoed_side=move.vetoed_side,
            hold_until=move.hold_until,
            decided_at=since,
        )
        return ApplicationDecision.objects.create(
            person=person,
            actor=actor,
            action=move.action,
            side=move.side,
            warnings=list(warnings),
            roles=[role.pk for role in roles],
            notice_state=(ApplicationDecision.NoticeState.PENDING if move.action == A.VETO else ""),
        )


def end_changed_hold(person) -> bool:
    """``person`` changed their application: if it is Held, the approval was of what they had
    sent before, so it is Waiting again and the next approval starts a new hold. Logged with no
    actor. Returns whether a hold ended. The caller holds the tournament lock."""
    if person.status != S.HELD:
        return False
    record(person, Move(S.APPLIED, "", "", None, "", A.CHANGED, _state(person)), actor=None)
    return True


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

    @property
    def held(self) -> bool:
        return self.person.status == S.HELD


def decision_toast_text(tournament, status, *, referee=True) -> str:
    """The applicant's toast for a decision; their status page matches on it to consume it, so
    it is stored in English."""
    if status == S.APPROVED:
        role = "referee" if referee else "volunteer"
        return f"You are now a {role} at {tournament.name}."  # not translated
    return f"Your request to volunteer at {tournament.name} was declined."  # not translated


def decide(
    person, move: Move, *, actor, roles=(), hold=None, sees_answers=False, warns=True
) -> Outcome:
    """Make ``move`` (from :func:`plan`) on ``person`` as ``actor`` (None: the hold ran out).
    Every decision goes through here: the decide button on any page, and :func:`expire_holds`.
    Runs in the caller's transaction, under the tournament lock; mail is the caller's.

    ``roles``: the roles picked with the approval. An approval that starts a hold needs at least
    one and keeps them on its step, to be given if the hold runs out; the step that accepts
    gives them (:func:`_accept`). ``hold``: on a confirmation or an expiry, the approve step
    that held the application (:func:`hold_steps`). ``sees_answers``: the decider reads referee
    answers (``core.people.referee_answers.may_see_answers``). ``warns``: the decider is shown
    the warnings of the roles given; a fellow volunteer sees no age, English level or
    qualification value.
    """
    starts_hold = move.action == A.APPROVE and move.status == S.HELD
    warnings = []
    if starts_hold:
        if not roles:
            raise Refused(
                _("Tick at least one role: the ticked roles are given if the hold runs out.")
            )
        warnings = role_warnings(person, roles)
    # ``record`` refuses a move planned from a state that is gone, so it runs before anything
    # else is written: a double click or a second decider changes nothing.
    decision = record(
        person,
        move,
        actor=actor,
        warnings=_stored_warnings(person, roles) if warnings else (),
        roles=roles if starts_hold else (),
    )
    if person.status != S.APPROVED:
        return Outcome(decision, warnings=warnings)
    expired = move.action == A.HOLD_EXPIRED
    what = "hold ran out" if expired else "approved"  # not translated
    reason = f"volunteer application {what}"  # not translated
    newly, referee = _accept(
        person, roles, by=actor, hold=hold, sees_answers=sees_answers, reason=reason
    )
    warnings = role_warnings(person, newly) if warns else []
    if warnings:
        decision.warnings = _stored_warnings(person, newly)
        decision.save(update_fields=["warnings"])
    return Outcome(decision, newly, warnings, referee)


def _stored_warnings(person, roles) -> list[str]:
    """The roles' warnings as the decision log keeps them: in English, whoever decides."""
    with override("en"):
        return role_warnings(person, roles)


def _accept(person, roles, *, by, hold, sees_answers, reason) -> tuple[list[Role], bool]:
    """Finish the acceptance of ``person`` that :func:`record` just logged: their sports, the
    application as the decider saw it, the ``roles`` (those ``hold`` picked as its approver's,
    the others as ``by``'s) and the applicant's toast. Returns the roles newly given and whether
    they are now a referee."""
    tournament = person.tournament
    accept_sports(person, person.join_link.join_disciplines if person.join_link_id else ())
    # The decider saw the application as it is now: what changes later is "updated".
    keep_application(person)
    if sees_answers:
        # Only organizers and the Soccer committee read the referee answers: a Rescue or
        # OnStage committee's decision leaves those rows for them.
        keep_decided(person)
    kept = [role for role in roles if hold and role.pk in hold.roles]
    added = [role for role in roles if role not in kept]
    with audit_context(additional_data={"reason": reason}):
        newly = give_picked_roles(person, kept, by=hold.actor) if kept else []
        newly += give_picked_roles(person, added, by=by)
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


def held_by(person) -> int | None:
    """The id of the user whose approval holds ``person``'s application: the actor of its last
    approve step. None for an application nobody holds."""
    if person.status != S.HELD:
        return None
    return (
        person.application_decisions.filter(action=A.APPROVE)
        .order_by("-created_at", "-id")
        .values_list("actor_id", flat=True)
        .first()
    )


def hold_steps(people) -> dict[int, ApplicationDecision]:
    """``{person id: last approve step}`` for the Held among ``people``, with its actor, in one
    query: the step that holds each one (its actor is :func:`held_by`)."""
    held = [person.pk for person in people if person.status == S.HELD]
    if not held:
        return {}
    steps = ApplicationDecision.objects.filter(person__in=held, action=A.APPROVE)
    # The last approve step wins.
    return {
        step.person_id: step for step in steps.select_related("actor").order_by("created_at", "id")
    }


def hold_roles(tournament, steps) -> dict[int, list[Role]]:
    """``{person id: roles}`` for approve ``steps`` that hold applications (:func:`hold_steps`):
    the roles each one picked that are still there, in the order picked, in one query."""
    steps = list(steps)
    ids = {pk for step in steps for pk in step.roles}
    roles = Role.objects.filter(tournament=tournament, pk__in=ids).select_related("league")
    by_pk = {role.pk: role for role in roles}
    return {step.person_id: [by_pk[pk] for pk in step.roles if pk in by_pk] for step in steps}


def accept_sports(person, disciplines=()) -> None:
    """Set the sports an accepted ``person`` helps with. A person with no sport yet gets the one
    sport their application is for (``Person.wished_sports``) and ``disciplines`` (when there is
    exactly one); ``disciplines`` (a join link's) are added either way."""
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


def expiring_holds(tournament, people) -> dict[int, tuple[ApplicationDecision, list[Role]]]:
    """``{person id: (approve step, roles)}`` for the Held among ``people`` whose hold runs out
    into an approval with roles: the step that holds each (:func:`hold_steps`) and the roles it
    picked that are still there (:func:`hold_roles`). A hold that cannot stays Held for a
    decider: one with no approve step, one whose picked roles are all gone, and one of a
    deactivated account."""
    steps = hold_steps(people)
    held = hold_roles(tournament, steps.values())
    return {
        person.pk: (steps[person.pk], roles)
        for person in people
        if (roles := held.get(person.pk)) and (person.user_id is None or person.user.is_active)
    }


def expire_holds(tournament, now) -> list[Outcome]:
    """Accept each Held application of ``tournament`` whose hold ran out with no decision from
    the other side and runs out into an approval (:func:`expiring_holds`), through
    :func:`decide`: the approval that started the hold stands, its picked roles are given as
    its approver's, and the referee answers count as read when that approver may read them.
    Returns the outcome of each (its decision has no actor)."""
    outcomes = []
    expired = list(
        Person.objects.filter(tournament=tournament, status=S.HELD, hold_until__lte=now)
        .select_related("join_link", "user")
        .order_by("hold_until", "id")
    )
    expiring = expiring_holds(tournament, expired)
    for person in expired:
        if person.pk not in expiring:
            continue
        hold, roles = expiring[person.pk]
        move = plan(
            person,
            A.HOLD_EXPIRED,
            mode=tournament.approval_mode,
            now=now,
            hold_hours=tournament.approval_hold_hours,
        )
        sees_answers = hold.actor is not None and may_see_answers(
            staff_snapshot(hold.actor, tournament)
        )
        outcomes.append(
            decide(
                person,
                move,
                actor=None,
                roles=roles,
                hold=hold,
                sees_answers=sees_answers,
                warns=False,
            )
        )
    return outcomes
