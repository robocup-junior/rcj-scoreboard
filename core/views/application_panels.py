"""What an approver sees of an application beside its answers: the rejection notice, the
comments, the decision log, the hold and the steps still open to them. Shared by the tabs of
Volunteer applications and by the person's page."""

from functools import cache, partial

from django.utils import timezone

from core.mail.volunteer_texts import OPEN_NOTICES, NoticeState, open_rejection_notices
from core.people.applications import add_role_picks, decider_kind
from core.people.approval import A, hold_steps
from core.people.approval_models import Side
from core.people.approvers import group_sides, may_move, viewer_rights
from core.people.comments import comment_choices, load_comments, visible_comments
from core.people.models import Person

# Keyed by the stored value: a TextChoices member does not hash as its value.
SIDE_NAMES = {Side.LOCAL.value: "LOC", Side.INTERNATIONAL.value: "International committees"}
_CONFIRMS = {
    Side.LOCAL.value: "the international committees",
    Side.INTERNATIONAL.value: "the LOC",
}
_NOTICE_NOTES = {
    NoticeState.PENDING: "Rejection e-mail not sent yet.",
    NoticeState.SKIPPED: "Rejection e-mail skipped, kept as a to-do.",
    NoticeState.SENT: "Rejection e-mail sent.",
    NoticeState.CANCELLED: "Rejection e-mail not sent: the veto was lifted.",
}
_STEP_NOTES = {A.APPROVE: "Hold started.", A.HOLD_EXPIRED: "Accepted."}


def hold_facts(person, step) -> dict:
    """Who holds ``person``'s application (``step``: the approve step that holds it), since when,
    and who has to confirm it."""
    return {
        "side": SIDE_NAMES.get(person.held_side, ""),
        "step": step,
        "until": person.hold_until,
        "waits_for": _CONFIRMS.get(person.held_side, "the other side"),
    }


def _notice_rank(person) -> int:
    """Open rejection notices first, the skipped ones before the rest."""
    notice = person.rejection_notice
    if notice is None:
        return 2
    return 0 if notice.notice_state == NoticeState.SKIPPED else 1


def mark_rows(view, people: list, tab: str) -> None:
    """Set on each of ``people`` (rows of ``core.people.applications.decidable_applications``)
    what the caller reads and does as an approver: ``rejection_notice`` (the open one, on the
    Rejected tab), ``comment_list``, ``comment_choices``, ``can_approve``, ``can_veto``,
    ``can_lift`` and ``hold``. A peer reads no comment and no notice. On the Rejected tab the
    open notices come first. The notices, comments and hold steps load in one query each."""
    user, tournament, staff = view.request.user, view.tournament, view.staff
    groups = cache(partial(group_sides, user, tournament))
    notices = {}
    if tab == "declined":
        for decision in open_rejection_notices(tournament):
            notices.setdefault(decision.person_id, decision)
    viewers = {
        person.pk: viewer_rights(user, tournament, staff, person, groups=groups)
        for person in people
    }
    load_comments([person for person in people if viewers[person.pk].sides])
    steps = hold_steps(people)
    now = timezone.now()
    for person in people:
        viewer = viewers[person.pk]
        step = steps.get(person.pk)
        can = partial(
            may_move,
            user,
            tournament,
            staff,
            person,
            now=now,
            groups=groups,
            holder=step.actor_id if step else None,
        )
        held = person.status == Person.Status.HELD
        person.rejection_notice = notices.get(person.pk) if viewer.sides else None
        person.comment_list = visible_comments(person, viewer)
        person.comment_choices = comment_choices(viewer, tournament)
        person.can_approve = person.awaits_decision and (not held or can(A.APPROVE))
        person.can_veto = person.awaits_decision and person.may_veto and (not held or can(A.VETO))
        person.can_lift = person.status == Person.Status.DECLINED and can(A.LIFT_VETO)
        person.hold = hold_facts(person, step) if held else None
    if tab == "declined":
        people.sort(key=_notice_rank)


def _describe(decision) -> str:
    """One line of the decision log: what was done and what became of its rejection e-mail."""
    notes = [f"{decision.get_action_display()}."]
    if decision.action in _STEP_NOTES and decision.side:
        notes.append(_STEP_NOTES[decision.action])
    if decision.notice_state:
        notes.append(_NOTICE_NOTES[decision.notice_state])
    return " ".join(notes)


def person_panels(view, person) -> dict:
    """The approver's panels of ``person``'s page: ``approval`` with the decision log, the
    comments the viewer may read, the visibilities they may post as and the steps open to them;
    an approval that accepts also sets the role picker on ``person``
    (``core.people.applications.add_role_picks``). Empty for someone who does not approve this
    application, and for a person who never applied."""
    user, tournament, staff = view.request.user, view.tournament, view.staff
    if person.applied_at is None and person.status == Person.Status.APPROVED:
        return {}
    viewer = viewer_rights(user, tournament, staff, person)
    if not viewer.sides:
        return {}
    held = person.status == Person.Status.HELD
    decisions = list(person.application_decisions.select_related("actor"))
    for decision in decisions:
        decision.side_name = SIDE_NAMES.get(decision.side, "")
        decision.what = _describe(decision)
    # The last approve step holds a Held application (core.people.approval.held_by).
    step = next((d for d in reversed(decisions) if d.action == A.APPROVE), None) if held else None
    can = partial(
        may_move,
        user,
        tournament,
        staff,
        person,
        now=timezone.now(),
        holder=step.actor_id if step else None,
    )
    waiting = person.status in (Person.Status.APPLIED, Person.Status.HELD)
    can_approve = waiting and can(A.APPROVE)
    kind = decider_kind(user, tournament, staff, person) if can_approve else None
    if kind:
        add_role_picks(user, tournament, [person], {person.pk: kind})
    return {
        "approval": {
            "decisions": decisions,
            "comments": visible_comments(person, viewer),
            "comment_choices": comment_choices(viewer, tournament),
            "can_approve": can_approve,
            "accepts": bool(kind) and person.accepts,
            "can_veto": waiting and can(A.VETO),
            "can_lift": person.status == Person.Status.DECLINED and can(A.LIFT_VETO),
            "hold": hold_facts(person, step) if held else None,
            "open_notice": any(d.notice_state in OPEN_NOTICES for d in decisions),
        }
    }
