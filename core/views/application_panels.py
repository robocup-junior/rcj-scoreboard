"""What an approver sees of an application beside its answers: the rejection notice, the
comments, the decision log, the hold and the steps still open to them. Shared by the tabs of
Volunteer applications and by the person's page."""

from datetime import timedelta
from functools import cache, partial

from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.people.applications import add_role_picks, decider_kind
from core.people.approval import A, hold_steps
from core.people.approval_models import Side
from core.people.approvers import group_sides, may_move, viewer_rights
from core.people.comments import comment_choices, load_comments, visible_comments
from core.people.models import Person
from core.people.rejection_notice import OPEN_NOTICES, NoticeState, open_rejection_notices

# Keyed by the stored value: a TextChoices member does not hash as its value.
SIDE_NAMES = {
    Side.LOCAL.value: "LOC",
    Side.INTERNATIONAL.value: gettext_lazy("International committees"),
}
_CONFIRMS = {
    Side.LOCAL.value: gettext_lazy("the international committees"),
    Side.INTERNATIONAL.value: gettext_lazy("the LOC"),
}
_NOTICE_NOTES = {
    NoticeState.PENDING: gettext_lazy("Rejection e-mail not sent yet."),
    NoticeState.SKIPPED: gettext_lazy("Rejection e-mail skipped, kept as a to-do."),
    NoticeState.SENT: gettext_lazy("Rejection e-mail sent."),
    NoticeState.CANCELLED: gettext_lazy("Rejection e-mail not sent: the veto was lifted."),
}
_STEP_NOTES = {
    A.APPROVE: gettext_lazy("Hold started."),
    A.HOLD_EXPIRED: gettext_lazy("Accepted."),
}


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
        "waits_for": _CONFIRMS.get(person.held_side, _("the other side")),
    }


def mark_steps(user, tournament, staff, person, *, viewer, step, now, groups=None) -> None:
    """Set on ``person`` the steps open to ``user`` and the hold: ``can_approve``, ``can_veto``,
    ``can_lift``, ``can_waitlist``, ``can_unlist`` and ``hold`` (``templates/people/_approval_actions.html`` draws the steps).
    ``viewer`` is the caller's ``core.people.approvers.viewer_rights``: an approver takes a step
    when :func:`core.people.approval.plan` lets them, and a viewer of no side is a fellow
    volunteer (``core.people.applications.decider_kind`` ``PEER``), who only approves a waiting
    application. ``step`` is the approve step that holds a Held application, ``groups``
    ``core.people.approvers.group_sides`` for a caller marking many (a callable)."""
    status = person.status
    held = status == Person.Status.HELD
    if viewer.sides:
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
        listed = status == Person.Status.WAITLISTED
        waiting = held or status == Person.Status.APPLIED
        person.can_approve = (waiting or listed) and can(A.APPROVE)
        person.can_veto = (waiting or listed) and can(A.VETO)
        person.can_waitlist = waiting and can(A.WAITLIST)
        person.can_unlist = listed and can(A.UNLIST)
        person.can_lift = status == Person.Status.DECLINED and can(A.LIFT_VETO)
    else:
        person.can_approve = status == Person.Status.APPLIED
        person.can_veto = person.can_lift = False
        person.can_waitlist = person.can_unlist = False
    person.hold = hold_facts(person, step, now) if held else None


def _notice_rank(person) -> int:
    """Open rejection notices first, the skipped ones before the rest."""
    notice = person.rejection_notice
    if notice is None:
        return 2
    return 0 if notice.notice_state == NoticeState.SKIPPED else 1


def mark_rows(view, people: list, tab: str) -> None:
    """Set on each of ``people`` (rows of ``core.people.applications.decidable_applications``)
    what the caller reads and does as an approver: ``rejection_notice`` (the open one, on the
    Declined tab), ``comment_list``, ``comment_choices`` and the steps open to them
    (:func:`mark_steps`). A peer reads no comment and no notice. On the Declined tab the open
    notices come first. The notices, comments and hold steps load in one query each."""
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
        person.rejection_notice = notices.get(person.pk) if viewer.sides else None
        person.comment_list = visible_comments(person, viewer)
        person.comment_choices = comment_choices(viewer, tournament)
        mark_steps(
            user,
            tournament,
            staff,
            person,
            viewer=viewer,
            step=steps.get(person.pk),
            now=now,
            groups=groups,
        )
    if tab == "declined":
        people.sort(key=_notice_rank)


def _describe(decision) -> str:
    """One line of the decision log: what was done and what became of its rejection e-mail."""
    notes = [f"{decision.get_action_display()}."]
    if decision.action in _STEP_NOTES and decision.side:
        notes.append(_STEP_NOTES[decision.action])
    if decision.notice_state:
        notes.append(_NOTICE_NOTES[decision.notice_state])
    return " ".join(str(note) for note in notes)


def person_panels(view, person) -> dict:
    """The approver's panels of ``person``'s page: ``approval`` with the decision log, the
    comments the viewer may read, the visibilities they may post as and whether a rejection
    e-mail is still open. ``person`` gets the steps open to the viewer (:func:`mark_steps`) and,
    with an approval among them, the role picker (``core.people.applications.add_role_picks``).
    Empty for someone who does not approve this application, and for a person who never
    applied."""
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
    mark_steps(user, tournament, staff, person, viewer=viewer, step=step, now=timezone.now())
    if person.can_approve:
        kind = decider_kind(user, tournament, staff, person)
        add_role_picks(user, tournament, [person], {person.pk: kind})
    return {
        "approval": {
            "decisions": decisions,
            "comments": visible_comments(person, viewer),
            "comment_choices": comment_choices(viewer, tournament),
            "open_notice": any(d.notice_state in OPEN_NOTICES for d in decisions),
        }
    }
