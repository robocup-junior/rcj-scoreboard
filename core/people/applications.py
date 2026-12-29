"""Volunteer applications: who may decide one, which ones a person may decide, and the roles
they may give with the decision (#221, #354).

An application is a ``Person`` who applied (``applied_at``): waiting with status ``applied``, then
``approved`` or ``declined``. Hosts decide any. A committee member decides applications for their
own sport (``Person.wished_sports``: the wished leagues' and roles' sports and the join link's
disciplines), and any with no wishes and no link discipline; one wishing only for roles of no
sport is the organizers' alone (Ruling AM). If the tournament allows it
(``volunteers_may_decide_requests``, on by default and turned off when the organizers choose the
international mode), an approved volunteer of the tournament decides the applications of their
own sport too: those whose wished sports include a sport of a
role they hold (a referee holds the Referee role, so soccer), and gives only roles of that sport
they hold themselves (Ruling AW). Nobody decides their own application.

An approved person who sends the form again or follows another join link stays approved with
their roles (Ruling G). Their personal details, days and review numbers are saved at once and
wait for nobody. A change of wishes, referee answers or join link sets ``wishes_changed_at``, so it
waits for a decider (:func:`wishes_changed`) and counts in the badge until one saves the person's
page (which clears it); a changed note waits to be marked as read (``core.people.updates``).
"""

from dataclasses import dataclass
from functools import cache

from django.db.models import F, Q, prefetch_related_objects
from django.utils import timezone
from django.utils.translation import gettext

from core.calendar.hours import day_label
from core.mail.volunteer_texts import link_draft_reminders
from core.models import Tournament
from core.models.hours import tournament_tz
from core.people.accommodation import block_choices
from core.people.approval import Rejected, hold_roles, hold_steps, waitlist_steps
from core.people.approval_models import ApplicationDecision, ApprovalMode
from core.people.approvers import committee_decides, group_sides, may_move
from core.people.availability import (
    availability_blocks,
    availability_problems,
    day_picks,
    save_days,
)
from core.people.default_roles import (
    RoleTick,
    assignable_keys,
    default_roles_for,
    in_role_order,
    is_committee,
)
from core.people.models import REFEREE_WISH, VOLUNTEER_WISH, Person, Role, share_leagues
from core.people.qualification_service import save_values
from core.people.role_rules import prefetch_requirements, role_warnings
from core.people.service import REFEREE_ROLE, assignable_roles, set_account
from core.people.updates import note_unread, referee_updated_ids, snapshot
from core.roles import ROLES, SPORTS_ORDERED, Cap, Sport

HOST_OR_COMMITTEE = "host_or_committee"
PEER = "peer"
GROUP = "group"

#: Approved, and their wishes or join link changed since the last decision.
CHANGED = Q(status=Person.Status.APPROVED, wishes_changed_at__isnull=False) & (
    Q(decided_at__isnull=True) | Q(wishes_changed_at__gt=F("decided_at"))
)
#: The statuses a decider still acts on: waiting, or held for the other side to confirm.
WAITING = (Person.Status.APPLIED, Person.Status.HELD)
#: Not accepted and not declined, for the applicant: the waiting list too, where nothing waits
#: for a decider.
UNDECIDED = (*WAITING, Person.Status.WAITLISTED)
#: Every application a decider still has to act on (the sidebar badge).
AWAITING = Q(status__in=WAITING) | CHANGED
#: What keeps the Volunteer applications pages open once a tournament's volunteers apply in the
#: slot manager (Ruling AV): every application a decider may still decide, the waiting list too,
#: and every veto whose rejection notice still waits there to be sent, so that it can be lifted.
#: Ask only whether there is any: a person with two notices matches twice.
OPEN = (
    Q(status__in=UNDECIDED)
    | CHANGED
    | Q(application_decisions__notice_state=ApplicationDecision.NoticeState.PENDING)
)


def wishes_changed(person) -> bool:
    """:data:`CHANGED` for one person."""
    return (
        person.status == Person.Status.APPROVED
        and person.wishes_changed_at is not None
        and (person.decided_at is None or person.wishes_changed_at > person.decided_at)
    )


def awaits_decision(person) -> bool:
    """:data:`AWAITING` for one person."""
    return person.status in WAITING or wishes_changed(person)


def shown_wishes(person) -> list[dict]:
    """``person``'s wishes, best first, each with the ``label`` the pages show: the referee wish
    reads as the role does everywhere else ("Soccer: Referee"), not as the wish's own name."""
    ranked = sorted(person.preferred_roles or [], key=lambda wish: wish["rank"])
    return [
        {**wish, "label": REFEREE_ROLE if wish["role_name"] == REFEREE_WISH else wish["role_name"]}
        for wish in ranked
    ]


def decider_kind(user, tournament, staff, applicant, *, peer=None, groups=None) -> str | None:
    """``HOST_OR_COMMITTEE``, ``GROUP``, ``PEER`` or ``None``: how ``user`` may decide
    ``applicant``. The first two are approvers (``core.people.approvers``); a fellow volunteer
    (``PEER``) approves a waiting application and settles an approved one's update, and has no
    say on a held or rejected one. ``peer`` answers :func:`peer_sports` and ``groups``
    ``core.people.approvers.group_sides`` when a caller deciding many asks them once
    (callables)."""
    if not user.is_authenticated or user.pk == applicant.user_id:
        return None
    if Cap.TOURNAMENT_SETTINGS in staff.caps() or committee_decides(staff, applicant):
        return HOST_OR_COMMITTEE
    if groups() if groups is not None else group_sides(user, tournament):
        return GROUP
    if applicant.status in (Person.Status.APPLIED, Person.Status.APPROVED):
        sports = peer() if peer is not None else peer_sports(user, tournament)
        if sports & applicant.wished_sports():
            return PEER
    return None


def link_sports(link) -> frozenset[str]:
    """The sports of the roles ``link`` names; roles of no sport add none. A link naming several
    sports is shown (the dashboard's Invite people card) only to people who hold all of them, so
    no volunteer who holds one sport can pass it on (:func:`join_summary`)."""
    return frozenset(sport for role in link.roles.all() if (sport := role.decided_by_sport))


def person_sports(person) -> set[str]:
    """The sports ``person`` belongs to: their wishes and join link (``wished_sports``), their
    disciplines, the sports of the roles they hold, and soccer for a referee record."""
    return person.wished_sports() | set(person.discipline_list) | held_sports(person)


def held_sports(person) -> set[str]:
    """The sports of the roles ``person`` holds, and soccer for a referee record."""
    from soccer.models import Referee

    sports = set()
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
    (the rule of :func:`core.people.approvers.committee_decides`, Ruling AM)."""
    sports = person_sports(person)
    if not sports:
        if person.preferred_roles:
            return []
        sports = {sport.value for sport in Sport}
    return [
        sport.value
        for sport in Sport
        if sport.value in sports and Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport)
    ]


def person_in_scope(staff, person) -> bool:
    """Whether ``staff`` may open ``person``'s page: organizers any, a committee the people of a
    sport it manages (:func:`scope_sports`)."""
    return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps() or bool(scope_sports(staff, person))


def peer_roles(user, tournament):
    """The roles of a sport ``user`` holds as an approved volunteer of ``tournament``, when the
    tournament lets volunteers decide, from its ``peer_approval_from`` date: what they decide for
    and may give (Ruling AW)."""
    if not user.is_authenticated or not tournament.volunteers_may_decide_requests:
        return Role.objects.none()
    if tournament.peer_approval_from and (
        timezone.localdate(timezone=tournament_tz(tournament)) < tournament.peer_approval_from
    ):
        return Role.objects.none()
    return (
        Role.objects.filter(
            tournament=tournament,
            assignments__person__user=user,
            assignments__person__status=Person.Status.APPROVED,
        )
        .filter(~Q(sport="") | Q(league__isnull=False))
        .select_related("league")
    )


def peer_sports(user, tournament) -> frozenset[str]:
    """The sports whose applications ``user`` decides as a fellow volunteer (Ruling AW)."""
    return frozenset(role.decided_by_sport for role in peer_roles(user, tournament))


def decidable_count(user, slug, staff, where=AWAITING) -> int:
    """How many of the tournament's applications matching ``where`` (default :data:`AWAITING`:
    the sidebar badge) ``user`` may decide, without building the rows. Keyed by slug so an
    organizer's badge costs one query; an unknown slug counts none."""
    if not user.is_authenticated:
        return 0
    awaiting = Person.objects.filter(where, tournament__slug=slug).exclude(user=user)
    if Cap.TOURNAMENT_SETTINGS in staff.caps():
        return awaiting.count()
    tournament = Tournament.objects.filter(slug=slug).first()
    if tournament is None:
        return 0
    people = share_leagues(
        awaiting.select_related("join_link").prefetch_related("join_link__roles"), tournament
    )
    sports = cache(lambda: peer_sports(user, tournament))
    groups = cache(lambda: group_sides(user, tournament))
    return sum(
        decider_kind(user, tournament, staff, person, peer=sports, groups=groups) is not None
        for person in people
    )


def decidable_applications(user, tournament, staff, people) -> list[Person]:
    """The applications among ``people`` (a queryset of the tournament's people) that ``user``
    may decide, in the queryset's order. Each gets ``wishes_changed``, ``referee_updated``,
    ``note_unread`` and ``updated`` (any of the three: the marker), and ``awaits_decision``
    (still applied: the Approved tab decides nothing); those awaiting a decision also get
    ``step`` and ``role_picks`` (:func:`add_role_picks`)."""
    people = share_leagues(
        people.select_related("user", "join_link", "decided_by", "accommodation").prefetch_related(
            "join_link__roles",
            "availability",
            "qualification_values",
            "review_offers",
            "application_decisions",
        ),
        tournament,
    )
    peer = cache(lambda: peer_sports(user, tournament))  # asked once, if at all
    groups = cache(lambda: group_sides(user, tournament))
    kinds = {
        person.pk: decider_kind(user, tournament, staff, person, peer=peer, groups=groups)
        for person in people
    }
    people = [person for person in people if kinds[person.pk]]
    # An organizer or the Soccer committee also has an update to settle when the referee's answers
    # differ from what they last decided on (core.people.updates); anyone else never sees it.
    referee_updated = referee_updated_ids(
        staff, [person for person in people if person.status == Person.Status.APPROVED]
    )
    for person in people:
        person.wishes_changed = wishes_changed(person)
        person.referee_updated = person.pk in referee_updated
        person.note_unread = note_unread(person)
        person.updated = person.wishes_changed or person.referee_updated or person.note_unread
        person.awaits_decision = person.status in UNDECIDED
    add_role_picks(user, tournament, [person for person in people if person.awaits_decision], kinds)
    return people


def decidable_requests(user, tournament, staff) -> list[Person]:
    """The tournament's waiting applications ``user`` may decide, oldest first."""
    return decidable_applications(
        user,
        tournament,
        staff,
        tournament.people.filter(status__in=WAITING).order_by("applied_at", "id"),
    )


def listed_requests(user, tournament, staff) -> list[Person]:
    """The applications on the tournament's waiting list ``user`` may decide, longest wait
    first."""
    return decidable_applications(
        user,
        tournament,
        staff,
        tournament.people.filter(status=Person.Status.WAITLISTED).order_by("decided_at", "id"),
    )


def liftable_vetoes(user, tournament, staff) -> list[Person]:
    """The rejected applications whose veto ``user`` may lift as a member of an approval group,
    oldest first: in the international mode those their group's side vetoed, in the regular mode
    every one. The dashboard lists them; a group member opens no applications list. Each gets
    ``can_lift`` for ``templates/people/_approval_actions.html``, and ``back_on_list`` when the
    lift puts it back on the waiting list."""
    groups = group_sides(user, tournament)
    if not groups:
        return []
    now = timezone.now()
    rejected = tournament.people.filter(status=Person.Status.DECLINED, applied_at__isnull=False)
    liftable = [
        person
        for person in rejected.order_by("applied_at", "id")
        if may_move(
            user,
            tournament,
            staff,
            person,
            ApplicationDecision.Action.LIFT_VETO,
            now=now,
            groups=lambda: groups,
        )
    ]
    listed = waitlist_steps(liftable)
    for person in liftable:
        person.can_lift, person.back_on_list = True, person.pk in listed
    return liftable


def offered_roles(user, tournament, kind, applicant=None) -> list[Role]:
    """The roles ``user`` may give with a decision of ``kind``: what they may assign on the
    People pages (organizers every role, a committee its sports' roles), and the permission
    roles they may pass on (:func:`core.people.default_roles.assignable_keys`: those they hold). A
    fellow volunteer (``PEER``) gives only the roles they hold themselves
    (:func:`peer_roles`) of the sports ``applicant`` wishes, never a committee role (Ruling AW).
    An approval group member (``GROUP``) is also offered the roles ``applicant`` wished for, but
    no committee role: the group accepts what the volunteer asked for, and may untick it.
    """
    if kind == PEER:
        sports = applicant.wished_sports() if applicant is not None else set()
        return [
            role
            for role in in_role_order(peer_roles(user, tournament).distinct())
            if not is_committee(role) and role.decided_by_sport in sports
        ]
    wanted = Q(pk__in=assignable_roles(user, tournament).values("pk")) | Q(
        permission__in=assignable_keys(user, tournament)
    )
    if kind == GROUP and applicant is not None:
        roles = Role.objects.filter(tournament=tournament).select_related("league")
        asked = wished_roles(applicant, roles)
        wanted |= Q(pk__in=[role.pk for role in asked if not is_committee(role)])
    return in_role_order(
        Role.objects.filter(wanted, tournament=tournament).select_related("league")
    )


def wish_role(wish, roles) -> Role | None:
    """The role of ``roles`` that one wish names: by name (a Referee wish: the referee role) in
    the wished league, else the one of no league."""
    name, league = wish["role_name"], (wish["league"] or "").strip().casefold()
    if name == REFEREE_WISH:
        named = [role for role in roles if role.is_referee]
    else:
        named = [role for role in roles if role.name.casefold() == name.strip().casefold()]
    in_league = [role for role in named if role.league_id and role.league.name.casefold() == league]
    general = [role for role in named if not role.league_id]
    return next(iter(in_league or general), None)


def _ranked(person) -> list[dict]:
    return sorted(person.preferred_roles or [], key=lambda wish: wish["rank"])


def wished_role(person, roles) -> Role | None:
    """The role of ``roles`` that ``person``'s first wish names (:func:`wish_role`)."""
    wishes = _ranked(person)
    return wish_role(wishes[0], roles) if wishes else None


def wished_roles(person, roles) -> list[Role]:
    """The roles of ``roles`` that ``person``'s wishes name, best first; a league pick without
    an offer to referee (a Volunteer wish) names none."""
    found = (wish_role(wish, roles) for wish in _ranked(person))
    return list(dict.fromkeys(role for role in found if role is not None))


def role_wish(role) -> dict:
    """A wish for ``role`` as ``Person.preferred_roles`` stores it, rank aside: a referee role is
    a Referee wish, which is the offer to referee (Ruling A)."""
    return {
        "role_name": REFEREE_WISH if role.is_referee else role.name,
        "league": role.league.name if role.league_id else None,
    }


def _with_league_picks(person, picks, answers) -> list[dict]:
    """``picks`` with the leagues ``person`` picked through a join link, which the volunteer page
    does not show: it sends one Referee pick without a league for all of them, and nothing for a
    Volunteer wish. The Referee leagues take the place of that pick (none when it was unticked),
    without those a filled-in referee card (``answers``) no longer names; the others come last."""
    roles = list(person.tournament.roles.select_related("league"))
    leagues = person.leagues_by_name
    on_card = {*answers["can"], *answers["want"]} if answers else set()
    in_place: dict[str, list[dict]] = {}
    last = []
    for wish in _ranked(person):
        if wish["role_name"] not in (REFEREE_WISH, VOLUNTEER_WISH) or not wish["league"]:
            continue
        if on_card and wish["role_name"] == REFEREE_WISH:
            league = leagues.get(wish["league"].strip().casefold())
            if league is None or league.pk not in on_card:
                continue
        role = wish_role(wish, roles)
        if role is None:
            last.append(wish)
        elif not role.league_id:  # a league role is a pick of its own on the page
            in_place.setdefault(role_wish(role)["role_name"], []).append(wish)
    kept = []
    for pick in picks:
        kept.extend((not pick["league"] and in_place.get(pick["role_name"])) or [pick])
    return kept + last


def rename_role_wishes(role, old_name: str, old_league: str | None, *, to=None) -> None:
    """Point the tournament's wishes for ``role`` under its ``old_name`` (in ``old_league``, the
    name of the league it had, or None) at its new name, or at the role ``to`` that replaces it:
    a wish names its role by name (:func:`role_wish`), so a rename or replacement would otherwise
    orphan it. A league role takes the wishes in its league; a general role those of no league,
    or of a league without a role of that name (:func:`wish_role`). A Referee wish names no
    role name."""
    old = old_name.strip().casefold()
    new_name = role_wish(to or role)["role_name"]
    if role.is_referee or old == new_name.strip().casefold():
        return
    own_league = old_league.strip().casefold() if old_league else None
    league_roles = Role.objects.filter(
        tournament=role.tournament_id, league__isnull=False, name__iexact=old_name.strip()
    ).values_list("league__name", flat=True)
    still_named = {name.strip().casefold() for name in league_roles}

    def renamed(wishes):
        out = []
        for wish in wishes or []:
            league = (wish["league"] or "").strip().casefold() or None
            ours = league == own_league if own_league else league not in still_named
            if wish["role_name"].strip().casefold() == old and ours:
                wish = {**wish, "role_name": new_name}
            out.append(wish)
        return out

    for person in Person.objects.filter(tournament=role.tournament_id).exclude(preferred_roles=[]):
        wishes = renamed(person.preferred_roles)
        if wishes != person.preferred_roles:
            person.preferred_roles = wishes
            # The copy a decider last saw is renamed too, so a rename marks nobody as updated.
            seen = person.application_decided or {}
            if "wishes" in seen:
                person.application_decided = {**seen, "wishes": renamed(seen["wishes"])}
            person.save(update_fields=["preferred_roles", "application_decided"])


def prefilled_roles(person, roles, defaults, *, every_wish=False) -> list[Role]:
    """The roles of ``roles`` the picker starts with for ``person``: the role of their first
    wish (``every_wish``: of each wish, for an approval group, :func:`offered_roles`) unless it
    carries a permission (an applicant never pre-ticks permissions for the decider; the
    referee role has none, so a Referee wish pre-ticks it, Ruling AO), plus the roles of the
    join link they came by, never a committee role (the decider ticks one by hand). A new
    application without a link starts from ``defaults`` (:func:`decision_defaults`); wishes
    changed after approval only from what they asked for."""
    if person.join_link_id:
        base = list(person.join_link.roles.all())
    elif wishes_changed(person):
        base = []
    else:
        base = defaults
    ids = {role.pk for role in base}
    if every_wish:
        wishes = wished_roles(person, roles)
    else:
        wishes = [wished] if (wished := wished_role(person, roles)) is not None else []
    ids |= {role.pk for role in wishes if not role.permission}
    return [role for role in roles if role.pk in ids and not is_committee(role)]


def decision_defaults(tournament, kind) -> list[Role]:
    """The tournament's default roles for a decision of ``kind``: none for a peer's when the
    tournament switched defaults off for people added by other volunteers."""
    return default_roles_for(tournament, self_added=kind == PEER)


def approval_step(person, tournament, kind) -> str:
    """The step an approval of ``kind`` takes on ``person``, as its button posts it
    (``core.people.approval.step_name``): ``confirm`` on a held application, ``approve`` when
    it accepts at once (a peer's, or an approver's in regular mode), else ``hold``: it starts
    the hold, and its picked roles are given if the hold runs out."""
    if person.status == Person.Status.HELD:
        return "confirm"
    if kind == PEER or tournament.approval_mode != ApprovalMode.INTERNATIONAL:
        return "approve"
    return "hold"


def picked_roles(posted, roles) -> list[Role] | None:
    """The roles of ``roles`` (what the decider is offered) whose ids were posted; ``None``
    when a posted id is none of them: the picker no longer offers a role it ticked (deleted, or
    no longer the decider's to give), or a crafted post adds one it never offered."""
    offered = {str(role.pk) for role in roles}
    ids = set(posted)
    if not ids <= offered:
        return None
    return [role for role in roles if str(role.pk) in ids]


def confirm_offer(roles, held) -> list[Role]:
    """What a decider confirming a hold is offered: ``roles``, those they may give, and
    ``held``, those the approval that started the hold picked
    (:func:`core.people.approval.hold_roles`), which they may keep even when they could not give
    them themselves."""
    known = {role.pk for role in roles}
    return in_role_order([*roles, *(role for role in held if role.pk not in known)])


def add_role_picks(user, tournament, people, kinds) -> list[Person]:
    """Give each of ``people`` ``role_picks`` (``RoleTick`` rows keyed by role id, for the Accept
    dialog's pick list): the roles ``user`` may give (:func:`offered_roles`), pre-ticked by
    :func:`prefilled_roles`; on a Held application the confirmer is offered the roles its hold
    started with too, which are the ones pre-ticked (:func:`confirm_offer`); ``role_warnings``,
    what the pre-ticked roles ask that the person falls short of (for the approvers: a fellow
    volunteer sees no age, English level or qualification value); ``role_idp``, the ids'
    prefix; ``block_picks``, the accommodation blocks to pick from (none for a fellow
    volunteer); ``step`` (:func:`approval_step`: the step the approval button posts); and
    ``cannot_hold``, an approval that would start a hold though ``user`` gives no role, which
    a hold needs (a junior exec holds none): the page offers no dialog, which could only refuse.
    ``kinds`` maps each person's pk to how ``user`` decides it; a peer's offer also depends on
    the person's wished sports."""
    offered, defaults = {}, {}
    blocks = block_choices(tournament)
    prefetch_related_objects(list(people), "qualification_values")
    held = hold_roles(tournament, hold_steps(people).values())
    prefetch_requirements([role for roles in held.values() for role in roles])
    for person in people:
        kind = kinds[person.pk]
        if kind == PEER:
            key = (kind, frozenset(person.wished_sports()))
        elif kind == GROUP:  # a group's offer holds the person's wishes
            key = (kind, person.pk)
        else:
            key = kind
        if key not in offered:
            offered[key] = offered_roles(user, tournament, kind, person)
            prefetch_requirements(offered[key])
        if kind not in defaults:
            defaults[kind] = decision_defaults(tournament, kind)
        roles = offered[key]
        if picked := held.get(person.pk):
            roles = confirm_offer(roles, picked)
            ticked = {role.pk for role in picked}
        else:
            prefilled = prefilled_roles(person, roles, defaults[kind], every_wish=kind == GROUP)
            ticked = {role.pk for role in prefilled}
        person.role_picks = [
            RoleTick(
                key=str(role.pk),
                label=role.label,
                summary=ROLES[role.permission].summary if role.permission in ROLES else "",
                checked=role.pk in ticked,
                disabled=False,
            )
            for role in roles
        ]
        shown = [] if kind == PEER else [role for role in roles if role.pk in ticked]
        person.role_warnings = role_warnings(person, shown)
        person.role_idp = f"application-{person.pk}-role"
        person.block_picks = [] if kind == PEER else blocks
        person.step = approval_step(person, tournament, kind)
        person.cannot_hold = person.step == "hold" and not roles
    return list(people)


#: The application fields a volunteer fills in besides names and wishes, stored as sent.
DETAILS = (
    "gender",
    "age",
    "english_proficiency",
    "tshirt_size",
    "languages",
    "dietary",
    "dietary_note",
    "other_limitations",
    "registration_support",
    "symposium_attending",
    "visa_letter",
    "availability_note",
    "travelling_with_team",
    "team_name",
    "staying_with_team",
    "arrival_at",
    "arrival_unknown",
    "departure_at",
    "departure_unknown",
    "application_note",
)
#: The details an accepted volunteer clears by sending them empty; another empty one keeps what
#: is stored.
CLEARED_WHEN_EMPTY = frozenset(
    {
        "dietary",
        "dietary_note",
        "other_limitations",
        "availability_note",
        "team_name",
        "staying_with_team",
        "arrival_at",
        "departure_at",
    }
)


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
    :data:`DETAILS` to what they sent; ``review_counts`` maps documents to how many of each
    they can review, or None (``documents.review_offers``). ``referee_answers`` is the referee
    card (``core.people.referee_answers``), None when it was not asked; ``availability`` maps
    each day they can help to None (the whole day) or a ``(from, to)`` pair, None when it was
    not asked (``core.people.availability``). ``qualifications`` maps custom qualifications to
    their values (``core.forms.qualification_fields``), ``""`` where not given.

    A declined (vetoed) person raises :class:`Rejected`: they apply again only once an approver
    lifts the veto. An application that is still waiting is replaced by this one and keeps the
    day it was first sent (``applied_at``, ``applied_late``) and, when no join link is passed, its
    own with the leagues picked there (:func:`_with_league_picks`); a held one stays held here,
    and the caller ends the hold when something changed
    (``core.people.approval.end_changed_hold``). An approved person stays
    approved, with name, decision, ``applied_at`` and roles unchanged: the application only adds
    to their wishes and replaces the details (with the note), referee answers, availability,
    review numbers and qualification values they filled in (a blank one keeps the stored value,
    so a review number is withdrawn by entering 0; an unticked yes/no qualification is a no).
    Details, days and review numbers are saved at once; when the wishes
    or the referee answers change, ``wishes_changed_at`` marks it for a decider
    (:func:`wishes_changed`, Rulings G and AE), and a changed note is marked by the copy taken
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
            gettext(
                "The organizers declined your earlier application to volunteer at this "
                "tournament, so it can't be sent again. Contact the organizers."
            )
        )
    if person.status == Person.Status.APPROVED:
        before, note = _application_state(person), person.application_note
        if not person.application_decided:
            # Approved without a decision (a link that approves at once, or added by hand): what
            # they had until now is what a decider would have seen.
            person.application_decided = snapshot(person)
        person.add_wishes(picks)
        person.add_referee_wishes(leagues, offer=offer)
        for name, value in details.items():
            # What the form left out is not in ``details`` at all, so it stays.
            if value not in (None, "", []) or name in CLEARED_WHEN_EMPTY:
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
        waits = person.pk is not None and person.applied_at is not None
        if waits and join_link is None:
            join_link = person.join_link
            picks = _with_league_picks(person, picks, referee_answers)
        person.first_name, person.last_name = first_name, last_name
        if person.status not in (Person.Status.HELD, Person.Status.WAITLISTED):
            # A held one keeps its hold until the caller knows that something changed, one on
            # the waiting list its place.
            person.status = Person.Status.APPLIED
            person.decided_by = person.decided_at = person.wishes_changed_at = None
            if not waits:
                person.applied_at = timezone.now()
                person.applied_late = applications_closed(tournament)
        person.preferred_roles = [{**pick, "rank": n} for n, pick in enumerate(picks, start=1)]
        if leagues or referee:
            # ``offer``, not ``referee``: a Soccer referee wish ticked on a link that enlists no
            # referees (Rescue, OnStage) is still the offer to referee, as on the volunteer page.
            person.set_referee_wishes(leagues, offer=offer)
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
            gettext("%(day)s: has a window past midnight, which only the organizers change")
            % {"day": day_label(day)}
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


# -- "What this means right now" (the People approvals box, CONCEPT-3) ----------------

#: One sentence per rule and state. ``{link}`` and ``{roles}`` are filled per join link. The panel
#: embeds this dict as JSON so ``static/js/join_panel.js`` says exactly the same words live.
SENTENCES = {
    "v2v_on": (
        "Volunteers with an account can accept waiting people who apply for their own "
        "sport, into the roles of that sport they hold themselves (a referee: soccer). "
        "Organizers and committees always can."
    ),
    "v2v_off": "Only organizers and committee members accept waiting people.",
    "form_on": "Anyone can apply on the tournament page; they wait for a decision.",
    "form_private": (
        "The application form is hidden because the tournament is private: nobody can apply "
        "until it is made public."
    ),
    "form_off": "The application form is off: nobody can apply on the tournament page.",
    "link_at_once": (
        "Whoever opens {link} (link or QR code) is added at once as {roles}. Nobody approves."
    ),
    "link_waits": "Whoever opens {link} waits for a decision, with {roles} pre-ticked.",
    "link_waits_no_roles": (
        "Whoever opens {link} waits for a decision. It has no roles, so it never adds people "
        "at once and gives them nothing to do."
    ),
    "links_none": "No join link is on.",
    "shown_on": (
        "Organizers see these links as QR codes on the tournament page. Staff, referees and "
        "volunteers who may accept applications see only the links of their own sport (and links "
        "with no sport), so they can show them to someone who turns up."
    ),
    "shown_on_staff": (
        "Organizers see these links as QR codes on the tournament page. Staff and referees see "
        "only the links of their own sport (and links with no sport). Volunteers do not see "
        "any: they cannot accept applications here."
    ),
    "shown_on_no_link": "Members would see the join links on the tournament page, but none is on.",
    "shown_off": "Only organizers see the join links (under People).",
    "warning": (
        "Volunteer-to-volunteer approval is on, but there is nothing for volunteers to approve "
        "and nothing they can show: the application form is off (or the tournament is private) "
        "and no join link is shown to members. Switch on the application form, or switch on a "
        "join link and show it to members."
    ),
    "warning_hidden_link": (
        "A link that adds people at once exists ({links}) but is not shown to members, so "
        "volunteers cannot pass it on; if you distribute it yourself, mark this as done."
    ),
    "warning_limited_links": (
        "Volunteer-to-volunteer approval is on, but nobody can apply. "
        "Volunteers can share these links ({links}) only if they belong to every sport "
        "listed on the link. Switch on the application form or show a join link with one "
        "sport or no sport. If you distribute the links yourself, mark this as done."
    ),
    "note": "Nobody can apply or join by link right now; organizers add people by hand.",
}


def _role_names(link) -> str:
    return ", ".join(role.label for role in in_role_order(link.roles.all()))


def _role_fingerprint(link) -> tuple:
    """The link's roles as the to-do key sees them: permission keys (as stored before roles
    existed, so a dismissal survives the cutover), else the role id."""
    return tuple(role.permission or f"role:{role.pk}" for role in in_role_order(link.roles.all()))


def join_summary(tournament, links, *, overrides=None) -> dict:
    """The lines, warning and note of the Approvals box for the tournament's current switches.

    ``links`` are the tournament's join links (deactivated ones are ignored). ``overrides`` maps a
    switch name to a value, for a state not saved yet. Returns ``lines``, ``warning`` ("" when
    none), ``note``, ``warning_key`` (changes with every switch or link that matters, for the
    "mark as done" to-do) and ``dismissed_key``.
    """
    import hashlib

    state = {
        "volunteers_may_decide_requests": tournament.volunteers_may_decide_requests,
        "accept_volunteer_requests": tournament.accept_volunteer_requests,
        "is_public": tournament.is_public,
        "is_archived": tournament.is_archived,
        "show_join_link_to_members": tournament.show_join_link_to_members,
        **(overrides or {}),
    }
    live = [lk for lk in links if lk.active and not lk.is_revoked]
    form_open = (
        state["accept_volunteer_requests"] and state["is_public"] and not state["is_archived"]
    )
    S = SENTENCES
    lines = [
        S["v2v_on"] if state["volunteers_may_decide_requests"] else S["v2v_off"],
    ]
    if form_open:
        lines.append(S["form_on"])
    elif state["accept_volunteer_requests"]:
        lines.append(S["form_private"])
    else:
        lines.append(S["form_off"])
    for link in live:
        if link.approves_at_once:
            lines.append(S["link_at_once"].format(link=link.label, roles=_role_names(link)))
        elif link.roles.all():
            lines.append(S["link_waits"].format(link=link.label, roles=_role_names(link)))
        else:
            lines.append(S["link_waits_no_roles"].format(link=link.label))
    if not live:
        lines.append(S["links_none"])
    if state["show_join_link_to_members"]:
        if not live:
            lines.append(S["shown_on_no_link"])
        elif state["volunteers_may_decide_requests"]:
            lines.append(S["shown_on"])
        else:
            lines.append(S["shown_on_staff"])
    else:
        lines.append(S["shown_off"])

    wait_source = form_open or any(not lk.approves_at_once for lk in live)
    direct_join = state["show_join_link_to_members"] and any(
        lk.approves_at_once and len(link_sports(lk)) <= 1 for lk in live
    )
    warning = note = ""
    if state["volunteers_may_decide_requests"] and not wait_source and not direct_join:
        warning = S["warning"]
        at_once = [lk.label for lk in live if lk.approves_at_once]
        if at_once and state["show_join_link_to_members"] and not state["is_archived"]:
            warning = S["warning_limited_links"].format(links=", ".join(at_once))
        elif at_once:
            warning += " " + S["warning_hidden_link"].format(links=", ".join(at_once))
    elif not state["volunteers_may_decide_requests"] and not wait_source and not direct_join:
        note = S["note"]
    fingerprint = repr(
        (
            sorted(state.items()),
            [(lk.pk, lk.label, lk.approves_at_once, _role_fingerprint(lk)) for lk in live],
        )
    )
    digest = hashlib.sha1(fingerprint.encode()).hexdigest()[:12]
    return {
        "lines": lines,
        "warning": warning,
        "note": note,
        "dismissed_key": f"volunteers:direct_join:{digest}",
    }


APPLICATIONS_LIST = "applications"

APPLICATION_TABS = (
    ("drafts", "Drafts", "tournament:applications_drafts"),
    ("waiting", "Waiting", "tournament:applications"),
    ("held", "Held", "tournament:applications_held"),
    ("waitlist", "Waiting list", "tournament:applications_waitlist"),
    ("approved", "Accepted", "tournament:applications_approved"),
    ("declined", "Declined", "tournament:applications_declined"),
    ("settings", "Settings", "tournament:applications_settings"),
)


def first_wish_sport(person) -> str:
    """The sport of ``person``'s best ranked wish; '' when it has none."""
    wishes = person.preferred_roles or []
    if not wishes:
        return ""
    wish = min(wishes, key=lambda wish: wish["rank"])
    if wish["league"]:
        league = person.leagues_by_name.get(wish["league"].strip().casefold())
        return league.league_type if league is not None else ""
    return person.role_wish_sport(wish)


@dataclass
class WishGroup:
    sport: str
    label: str
    people: list
    folded: bool = False


def wish_groups(people, picked_sports=()) -> list[WishGroup]:
    """Group ``people`` by :func:`first_wish_sport` in site sport order."""
    from core.people.role_tokens import GENERAL_GROUP_LABEL

    by_sport: dict[str, list] = {}
    for person in people:
        by_sport.setdefault(first_wish_sport(person), []).append(person)
    picked = set(picked_sports)
    groups = []
    for sport in [*(s.value for s in SPORTS_ORDERED), ""]:
        if sport not in by_sport:
            continue
        label = Sport(sport).label if sport else GENERAL_GROUP_LABEL
        groups.append(
            WishGroup(sport, label, by_sport[sport], bool(picked) and sport not in picked)
        )
    return groups
