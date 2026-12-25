"""Volunteer applications: recording one, listing those a person may decide, and the roles the
picker of a decision offers.

An application is a ``Person`` who applied (``applied_at``): waiting with status ``applied``, then
``approved`` or ``declined``. Who decides one is ``core.people.approvers.Approver``; making the
decision is ``core.people.decisions``.

An approved person who sends the form again or follows another join link stays approved with
their roles. Their personal details, days and review numbers are saved at once and
wait for nobody. A change of wishes, referee answers or join link sets ``wishes_changed_at``, so it
waits for a decider (:func:`wishes_changed`) and counts in the badge until one saves the person's
page (which clears it); a changed note waits to be marked as read (``core.people.updates``).
"""

from dataclasses import dataclass

from django.db.models import F, Q, prefetch_related_objects
from django.utils import timezone

from core.calendar.hours import day_label
from core.mail.volunteer_texts import link_draft_reminders
from core.models import Tournament
from core.models.hours import tournament_tz
from core.people.accommodation_beds import block_choices
from core.people.approval import Rejected, hold_roles, hold_steps
from core.people.approval_models import ApplicationDecision, ApprovalMode
from core.people.approvers import GROUP, PEER, Approver
from core.people.availability import (
    availability_blocks,
    availability_problems,
    day_picks,
    save_days,
)
from core.people.default_roles import RoleTick, in_role_order, is_committee
from core.people.models import LEAGUE_PICKS, REFEREE_WISH, Person, Role, league_picks, share_leagues
from core.people.qualification_service import save_values
from core.people.role_rules import prefetch_requirements, role_warnings
from core.people.service import set_account
from core.people.updates import note_unread, referee_updated_ids, snapshot
from core.people.wishes import role_wish, wished_roles
from core.roles import ROLES, Cap, Sport

#: Approved, and their wishes or join link changed since the last decision.
CHANGED = Q(status=Person.Status.APPROVED, wishes_changed_at__isnull=False) & (
    Q(decided_at__isnull=True) | Q(wishes_changed_at__gt=F("decided_at"))
)
#: The statuses a decider still acts on: waiting, or held for the other side to confirm.
WAITING = (Person.Status.APPLIED, Person.Status.HELD)
#: Every application a decider still has to act on (the sidebar badge).
AWAITING = Q(status__in=WAITING) | CHANGED


def wishes_changed(person) -> bool:
    """:data:`CHANGED` for one person."""
    return (
        person.status == Person.Status.APPROVED
        and person.wishes_changed_at is not None
        and (person.decided_at is None or person.wishes_changed_at > person.decided_at)
    )


def person_sports(person) -> set[str]:
    """The sports ``person`` belongs to: their wishes and join link (``wished_sports``), their
    disciplines, the sports of the roles they hold, and soccer for a referee record."""
    from soccer.models import Referee

    sports = person.wished_sports() | set(person.discipline_list)
    for assignment in person.assignments.select_related("role__league"):
        role = assignment.role
        sports.add(role.sport or (role.league.league_type if role.league_id else ""))
    if Referee.objects.filter(person=person).exists():
        sports.add(Sport.SOCCER.value)
    sports.discard("")
    return sports


def scope_sports(staff, person) -> list[str]:
    """The sports of ``person`` whose people ``staff`` manages (``volunteers.manage`` there), in
    the order of the sports: the committee's way to the person's page. Someone of no sport is any
    committee's, unless their wishes name only roles of no sport: then the organizers' alone
    (as ``core.people.approvers.Approver`` decides their application)."""
    sports = person_sports(person)
    if not sports:
        if person.preferred_roles:
            return []
        sports = {sport.value for sport in Sport}
    return [sport.value for sport in Sport if sport.value in sports & staff.managed_sports]


def person_in_scope(staff, person) -> bool:
    """Whether ``staff`` may open ``person``'s page: organizers any, a committee the people of a
    sport it manages (:func:`scope_sports`)."""
    return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps() or bool(scope_sports(staff, person))


def decidable_count(approver, where=AWAITING) -> int:
    """How many of the tournament's applications matching ``where`` ``approver`` may decide,
    without building the rows."""
    people = approver.tournament.people.filter(where).exclude(user=approver.user)
    if approver.organizer:
        return people.count()
    people = share_leagues(
        people.select_related("join_link").prefetch_related("join_link__roles"),
        approver.tournament,
    )
    return sum(approver.kind(person) is not None for person in people)


def awaiting_count(user, slug, staff) -> int:
    """:func:`decidable_count` of :data:`AWAITING` for the sidebar badge, which knows only the
    tournament's ``slug``: an organizer's costs one query, and an unknown slug counts none."""
    if Cap.TOURNAMENT_SETTINGS in staff.caps():
        return Person.objects.filter(AWAITING, tournament__slug=slug).exclude(user=user).count()
    tournament = Tournament.objects.filter(slug=slug).first()
    return decidable_count(Approver(user, tournament, staff)) if tournament else 0


def decidable_applications(approver, people) -> list[Person]:
    """The applications among ``people`` (a queryset of the tournament's people) that
    ``approver`` may decide, in the queryset's order. Each gets ``wishes_changed``,
    ``referee_updated``, ``note_unread`` and ``updated`` (any of the three: the marker), and
    ``awaits_decision`` (still applied: the Approved tab decides nothing); those awaiting a
    decision also get ``step`` and ``role_picks`` (:func:`add_role_picks`)."""
    people = [
        person
        for person in share_leagues(
            people.select_related("user", "join_link", "decided_by").prefetch_related(
                "join_link__roles", "availability", "qualification_values", "review_offers"
            ),
            approver.tournament,
        )
        if approver.kind(person)
    ]
    # An organizer or the Soccer committee also has an update to settle when the referee's answers
    # differ from what they last decided on (core.people.updates); anyone else never sees it.
    referee_updated = referee_updated_ids(
        approver.staff, [person for person in people if person.status == Person.Status.APPROVED]
    )
    for person in people:
        person.wishes_changed = wishes_changed(person)
        person.referee_updated = person.pk in referee_updated
        person.note_unread = note_unread(person)
        person.updated = person.wishes_changed or person.referee_updated or person.note_unread
        person.awaits_decision = person.status in WAITING
    add_role_picks(approver, [person for person in people if person.awaits_decision])
    return people


def decidable_requests(approver) -> list[Person]:
    """The tournament's waiting applications ``approver`` may decide, oldest first."""
    return decidable_applications(
        approver,
        approver.tournament.people.filter(status__in=WAITING).order_by("applied_at", "id"),
    )


def liftable_vetoes(approver) -> list[Person]:
    """The rejected applications whose veto ``approver`` may lift as a member of an approval
    group, oldest first: in the international mode those their group's side vetoed, in the
    regular mode every one. The dashboard lists them; a group member opens no applications list.
    Each gets ``can_lift`` for ``templates/people/_approval_actions.html``."""
    if not approver.group_sides:
        return []
    rejected = approver.tournament.people.filter(
        status=Person.Status.DECLINED, applied_at__isnull=False
    )
    liftable = [
        person
        for person in rejected.order_by("applied_at", "id")
        if approver.may(person, ApplicationDecision.Action.LIFT_VETO)
    ]
    for person in liftable:
        person.can_lift = True
    return liftable


@dataclass(frozen=True)
class RoleOffer:
    """What the role picker of a decision shows: the ``roles`` the decider may give, and those of
    them that start ``ticked``."""

    roles: list[Role]
    ticked: list[Role]


def role_offer(approver, person, held=()) -> RoleOffer:
    """The picker's roles for ``approver``'s decision on ``person``
    (``core.people.approvers.Approver.offered_roles``).

    The role of their first wish starts ticked (for an approval group: of each wish) unless it
    carries a permission, which an applicant never pre-ticks for the decider (the referee role
    has none); so do the roles of the join link they came by. A new application without a link
    starts from the default roles instead, wishes changed after approval only from what they
    asked for. A committee role never starts ticked: the decider ticks one by hand.

    ``held``: on a confirmation, the roles the approval that started the hold picked
    (:func:`core.people.approval.hold_roles`). They are offered even when the confirmer could not
    give them, and are the ones ticked."""
    roles = approver.offered_roles(person)
    if held:
        known = {role.pk for role in roles}
        extra = [role for role in held if role.pk not in known]
        return RoleOffer(in_role_order([*roles, *extra]), list(held))
    if person.join_link_id:
        start = person.join_link.roles.all()
    elif wishes_changed(person):
        start = ()
    else:
        start = approver.default_roles(person)
    wished = wished_roles(person, roles, first_only=approver.kind(person) != GROUP)
    ids = {role.pk for role in start} | {role.pk for role in wished if not role.permission}
    return RoleOffer(roles, [role for role in roles if role.pk in ids and not is_committee(role)])


def approval_step(approver, person) -> str:
    """The step an approval by ``approver`` takes on ``person``, as its button posts it
    (``core.people.approval.step_name``): ``confirm`` on a held application, ``approve`` when
    it accepts at once (a peer's, or an approver's in regular mode), else ``hold``: it starts
    the hold, and its picked roles are given if the hold runs out."""
    if person.status == Person.Status.HELD:
        return "confirm"
    international = approver.tournament.approval_mode == ApprovalMode.INTERNATIONAL
    return "hold" if international and approver.kind(person) != PEER else "approve"


def add_role_picks(approver, people) -> None:
    """Give each of ``people``, whom ``approver`` may decide, what the Accept dialog draws:

    - ``role_picks``: ``RoleTick`` rows keyed by role id (:func:`role_offer`), and ``role_idp``,
      the ids' prefix;
    - ``role_warnings``: what the ticked roles ask that the person falls short of (for the
      approvers: a fellow volunteer sees no age, English level or qualification value);
    - ``block_picks``: the accommodation blocks to pick from (none for a fellow volunteer);
    - ``step``: the step the approval button posts (:func:`approval_step`);
    - ``cannot_hold``: an approval that would start a hold though ``approver`` gives no role,
      which a hold needs (a junior exec holds none). The page then offers no dialog, which could
      only refuse."""
    blocks = block_choices(approver.tournament)
    prefetch_related_objects(people, "qualification_values")
    held = hold_roles(approver.tournament, hold_steps(people).values())
    prefetch_requirements([role for roles in held.values() for role in roles])
    for person in people:
        offer = role_offer(approver, person, held.get(person.pk, ()))
        prefetch_requirements(offer.roles)
        ticked = {role.pk for role in offer.ticked}
        peer = approver.kind(person) == PEER
        person.role_picks = [
            RoleTick(
                key=str(role.pk),
                label=role.label,
                summary=ROLES[role.permission].summary if role.permission in ROLES else "",
                checked=role.pk in ticked,
                disabled=False,
            )
            for role in offer.roles
        ]
        person.role_warnings = (
            [] if peer else role_warnings(person, [r for r in offer.roles if r.pk in ticked])
        )
        person.role_idp = f"application-{person.pk}-role"
        person.block_picks = [] if peer else blocks
        person.step = approval_step(approver, person)
        person.cannot_hold = person.step == "hold" and not offer.roles


def applications_closed(tournament, now=None) -> bool:
    """Whether the tournament's closing date (``volunteer_applications_close_on``) has passed on
    the tournament's own calendar. The form still takes applications then, marked late
    (``applied_late``); drafts get no more reminders (``core.people.drafts``)."""
    close_on = tournament.volunteer_applications_close_on
    return bool(close_on) and timezone.localdate(now, timezone=tournament_tz(tournament)) > close_on


def applicant_person(tournament, user) -> Person | None:
    """The person an application by ``user`` updates in ``tournament``: theirs by account, else
    the unlinked person with their e-mail (one an organizer added by hand); None for a new one."""
    person = tournament.people.filter(user=user).first()
    email = (user.email or "").strip().lower()
    if person is None and email:
        person = tournament.people.filter(email__iexact=email, user=None).first()
    return person


def record_application(
    tournament,
    user,
    *,
    first_name,
    last_name,
    wishes=(),
    leagues=(),
    referee=False,
    join_link=None,
    details=None,
    review_counts=None,
    referee_answers=None,
    availability=None,
    qualifications=None,
) -> Person:
    """``user``'s person at ``tournament``, now waiting with this application (``applied``).

    Found by account, then as an unlinked person with their e-mail (linked now), else created.
    ``wishes`` are the roles they wish for, best first (:func:`role_wish`: a wish of the referee
    role is the offer to referee). ``leagues`` are the leagues a join link that enlists referees
    asked for, ranked after those: Referee wishes when they offer to referee (``referee``,
    ``Person.offers_to_referee``), else Volunteer wishes. ``details`` maps fields of
    ``Person.DETAILS`` to what they sent; ``review_counts`` maps documents to how many of each
    they can review, or None (``documents.review_offers``). ``referee_answers`` is the referee
    card (``core.people.referee_answers``), None when it was not asked; ``availability`` maps
    each day they can help to None (the whole day) or a ``(from, to)`` pair, None when it was
    not asked (``core.people.availability``). ``qualifications`` maps custom qualifications to
    their values (``core.forms.person_fields``), ``""`` where not given.

    A declined (vetoed) person raises :class:`Rejected`: they apply again only once an approver
    lifts the veto. A held person stays held,
    with its hold and approval (only its details and wishes change). An approved person stays
    approved, with name, decision, ``applied_at`` and roles unchanged: the application only adds
    to their wishes and replaces the details (with the note), referee answers, availability,
    review numbers and qualification values they filled in (a blank one keeps the stored value,
    so a review number is withdrawn by entering 0; an unticked yes/no qualification is a no).
    Details, days and review numbers are saved at once; when the wishes
    or the referee answers change, ``wishes_changed_at`` marks it for a decider
    (:func:`wishes_changed`), and a changed note is marked by the copy taken
    here (``core.people.updates``). For the volunteer to-do, ``note_changed_at`` dates a changed
    note and ``referee_answers_changed_at`` changed referee answers: saving the page as another
    sport's committee clears ``wishes_changed_at`` while the answers still wait for the Soccer
    committee.
    The caller holds the tournament lock.
    """
    from documents.review_offers import save_offers

    picks = [role_wish(role) for role in wishes]
    offer = referee or any(pick["role_name"] == REFEREE_WISH for pick in picks)
    details = details or {}
    person = applicant_person(tournament, user)
    if person is None:
        # The address may belong to another account's person here: then this one has none.
        email = (user.email or "").strip().lower()
        taken = bool(email) and tournament.people.filter(email__iexact=email).exists()
        person = Person(
            tournament=tournament,
            user=user,
            email="" if taken else email,
            status=Person.Status.APPLIED,
        )
    if person.status == Person.Status.DECLINED:
        raise Rejected(
            "The organizers declined your earlier application to volunteer at this tournament, "
            "so it can't be sent again. Contact the organizers."
        )
    if person.status == Person.Status.APPROVED:
        before, note = _application_state(person), person.application_note
        if not person.application_decided:
            # Approved without a decision (a link that approves at once, or added by hand): what
            # they had until now is what a decider would have seen.
            person.application_decided = snapshot(person)
        person.add_wishes([*picks, *league_picks(leagues, offer=offer)])
        for name, value in details.items():
            # A dietary section the form sent empty clears the answers; one it left out is not in
            # ``details`` at all, so they stay.
            if value not in (None, "", []) or name in ("dietary", "dietary_note"):
                setattr(person, name, value)
        if referee_answers:
            person.referee_answers = referee_answers
        new_link = join_link is not None and join_link.pk != person.join_link_id
        # Offering to referee while they hold no referee role is new even when the wishes read
        # the same (their record is gone or they were taken off it). One who holds the role,
        # active or not, sends nothing new: a decider sets them active again if they wish.
        re_offer = offer and not any(
            assignment.role.is_referee for assignment in person.assignments.select_related("role")
        )
    else:
        person.first_name, person.last_name = first_name, last_name
        if person.status != Person.Status.HELD:
            # A held one keeps its hold and approval; a waiting one starts over.
            person.status = Person.Status.APPLIED
            person.decided_by = person.decided_at = person.wishes_changed_at = None
            person.applied_at = timezone.now()
            person.applied_late = applications_closed(tournament)
        if leagues or referee:
            # ``offer``, not ``referee``: a Soccer referee wish ticked on a link that enlists no
            # referees (Rescue, OnStage) is still the offer to referee, as on the volunteer page.
            picks = [pick for pick in picks if pick["role_name"] not in LEAGUE_PICKS]
            picks += league_picks(leagues, offer=offer)
        person.set_wishes(picks)
        for name, value in details.items():
            setattr(person, name, value)
        person.referee_answers = referee_answers or {}
    if join_link is not None or person.status != Person.Status.APPROVED:
        person.join_link = join_link  # an approved person's link stays when none is passed
    person.save()
    set_account(person, user)  # an unlinked person found by their e-mail is linked now
    link_draft_reminders(person)
    approved = person.status == Person.Status.APPROVED
    if availability is not None and not approved:
        save_days(person, availability)
    elif availability:
        # An approved person's days not ticked stay, and so does a day whose pick is what they
        # have (a day with several windows keeps them): only the days that differ are rewritten.
        # So does a day this would take a referee off an assigned match, or that holds a window
        # past midnight: those stay as they are and are named in ``availability_kept``, for the
        # person to ask the organizers about (no decider is asked: nothing waits for one).
        have = day_picks(person)
        differing = {day for day, pick in availability.items() if have.get(day, "off") != pick}
        crossing, problems = availability_blocks(person, availability, differing)
        person.availability_kept = [
            f"{day_label(day)}: has a window past midnight, which only the organizers change"
            for day in sorted(crossing)
        ]
        writable = differing - crossing
        if problems:
            writable = set()
            for day in sorted(differing - crossing):
                if day_problems := availability_problems(person, availability, {day}):
                    person.availability_kept.extend(day_problems)
                else:
                    writable.add(day)
        save_days(person, availability, days=writable)
    if qualifications:
        save_values(person, qualifications, keep_blank=approved)
    counts = review_counts or {}
    if approved:
        counts = {doc: count for doc, count in counts.items() if count is not None}
    save_offers(person, counts, replace=not approved)
    if approved:
        changed = []
        after = _application_state(person)
        if new_link or re_offer or after != before:
            changed.append("wishes_changed_at")
        if after["answers"] != before["answers"]:
            changed.append("referee_answers_changed_at")
        if person.application_note != note:
            changed.append("note_changed_at")
        if changed:
            now = timezone.now()
            for field in changed:
                setattr(person, field, now)
            person.save(update_fields=changed)
    return person


def _application_state(person) -> dict:
    """What an application can change on an approved person that waits for a decider: their
    wishes and referee answers. The rest is saved at once."""
    from core.people.referee_answers import normalized_answers

    answers = normalized_answers(person.referee_answers)
    return {"wishes": list(person.preferred_roles or []), "answers": answers}
