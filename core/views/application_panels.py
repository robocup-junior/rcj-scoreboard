"""What an approver sees of an application beside its answers: the rejection notice, the
comments, the decision log, the hold and the steps still open to them. Shared by the tabs of
Volunteer applications and by the person's page."""

from datetime import timedelta
from functools import partial

from django.utils import timezone

from core.people.applications import add_role_picks
from core.people.approval import A, hold_steps
from core.people.approval_models import Side
from core.people.comments import comment_choices, load_comments, visible_comments
from core.people.models import Person
from core.people.rejection_notice import OPEN_NOTICES, NoticeState, open_rejection_notices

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


def hold_facts(person, step, now) -> dict:
    """Who holds ``person``'s application (``step``: the approve step that holds it), until when,
    and who has to confirm it. ``soon``: under a minute is left, or the hold ran out and waits for
    the hold check, where ``timeuntil`` would say "0 minutes"."""
    until = person.hold_until
    return {
        "side": SIDE_NAMES.get(person.held_side, ""),
        "step": step,
        "until": until,
        "soon": until is not None and until - now < timedelta(minutes=1),
        "waits_for": _CONFIRMS.get(person.held_side, "the other side"),
    }


def mark_steps(approver, person, step) -> None:
    """Set on ``person`` the steps open to ``approver`` (``core.people.approvers.Approver.may``)
    and the hold: ``can_approve``, ``can_veto``, ``can_lift`` and ``hold``
    (``templates/people/_approval_actions.html`` draws the steps). ``step`` is the approve step that
    holds a Held application."""
    now = timezone.now()
    can = partial(approver.may, person, now=now, holder=step.actor_id if step else None)
    person.can_approve = can(A.APPROVE)
    person.can_veto = can(A.VETO)
    person.can_lift = can(A.LIFT_VETO)
    person.hold = hold_facts(person, step, now) if person.status == Person.Status.HELD else None


def _notice_rank(person) -> int:
    """Open rejection notices first, the skipped ones before the rest."""
    notice = person.rejection_notice
    if notice is None:
        return 2
    return 0 if notice.notice_state == NoticeState.SKIPPED else 1


def mark_rows(approver, people: list, tab: str) -> None:
    """Set on each of ``people`` (rows of ``core.people.applications.decidable_applications``)
    what ``approver`` reads and does: ``rejection_notice`` (the open one, on the
    Declined tab), ``comment_list``, ``comment_choices`` and the steps open to them
    (:func:`mark_steps`). A peer reads no comment and no notice. On the Declined tab the open
    notices come first. The notices, comments and hold steps load in one query each."""
    notices = {}
    if tab == "declined":
        for decision in open_rejection_notices(approver.tournament):
            notices.setdefault(decision.person_id, decision)
    load_comments([person for person in people if approver.sides(person)])
    steps = hold_steps(people)
    for person in people:
        person.rejection_notice = notices.get(person.pk) if approver.sides(person) else None
        person.comment_list = visible_comments(approver, person)
        person.comment_choices = comment_choices(approver, person)
        mark_steps(approver, person, steps.get(person.pk))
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


def person_panels(approver, person) -> dict:
    """The approver's panels of ``person``'s page: ``approval`` with the decision log, the
    comments ``approver`` may read, the visibilities they may post as and whether a rejection
    e-mail is still open. ``person`` gets the steps open to them (:func:`mark_steps`) and,
    with an approval among them, the role picker (``core.people.applications.add_role_picks``).
    Empty for someone who does not approve this application, and for a person who never
    applied."""
    if person.applied_at is None and person.status == Person.Status.APPROVED:
        return {}
    if not approver.sides(person):
        return {}
    held = person.status == Person.Status.HELD
    decisions = list(person.application_decisions.select_related("actor"))
    for decision in decisions:
        decision.side_name = SIDE_NAMES.get(decision.side, "")
        decision.what = _describe(decision)
    # The last approve step holds a Held application (core.people.approval.held_by).
    step = next((d for d in reversed(decisions) if d.action == A.APPROVE), None) if held else None
    mark_steps(approver, person, step)
    if person.can_approve:
        add_role_picks(approver, [person])
    return {
        "approval": {
            "decisions": decisions,
            "comments": visible_comments(approver, person),
            "comment_choices": comment_choices(approver, person),
            "open_notice": any(d.notice_state in OPEN_NOTICES for d in decisions),
        }
    }
