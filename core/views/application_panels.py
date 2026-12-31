"""What a decider sees of an application beside its answers: the "Not accepted" mail, the notes,
the decision log, where the application is and the steps open to them. Shared by the tabs of
Volunteer applications, the dashboard and the person's page."""

from functools import cache, partial

from django.db.models import prefetch_related_objects

from core.enquiries.conversation import load_conversations
from core.people.applications import add_group_picks
from core.people.approval import EXEC, LEAGUE, LOC, SEAT_NAMES, VOLUNTEER, A
from core.people.approvers import (
    committee_decides,
    committee_reads,
    deciding_regions,
    loc_regions,
    may_move,
    viewer_rights,
    with_loc,
)
from core.people.availability import availability_lines, day_picks, whole_day_hours
from core.people.comments import load_comments, visible_comments
from core.people.group_sport import routed_sport
from core.people.history import mark_history
from core.people.models import Person
from core.people.rejection_notice import OPEN_NOTICES, NoticeState, open_rejection_notices
from core.people.wish_groups import preferred_leagues
from core.roles import Sport

_NOTICE_NOTES = {
    NoticeState.PENDING: "Email not sent yet.",
    NoticeState.SKIPPED: "Email skipped, kept as a to-do.",
    NoticeState.SENT: "Email sent.",
    NoticeState.CANCELLED: "Email not sent: the application was reopened.",
}
#: The steps ``mark_steps`` offers, by the name the templates ask for (``person.can_...``).
STEPS = {
    "approve": A.APPROVE,
    "choose": A.CHOOSE,
    "league": A.LEAGUE,
    "back": A.HAND_BACK,
    "ask": A.ASK,
    "unlist": A.UNLIST,
    "veto": A.VETO,
    "lift": A.LIFT_VETO,
    "withdraw": A.WITHDRAW,
}
#: The steps whose note is a reason. Questions and answers are in the conversation
#: (``core.enquiries.conversation``).
_SAID = {
    A.HAND_BACK: "Handed back",
    A.WITHDRAW: "Withdrawn",
}
#: Who did it, in "Handed back by the ...".
_BY_SEAT = {
    EXEC: "organizers",
    LEAGUE: "league committee",
    LOC: "LOC",
    VOLUNTEER: "volunteer",
}


def mark_application(people: list, tournament) -> None:
    """Set on each of ``people`` what a list shows of their application: ``preferred_leagues``,
    and for ``templates/people/_full_application.html`` ``ranked_wishes`` and
    ``availability_lines``; ``day_strip`` for ``templates/people/_day_strip.html``."""
    from core.calendar.hours import availability_days
    from core.people.applications import shown_wishes

    prefetch_related_objects(people, "availability")
    days, whole = availability_days(tournament), whole_day_hours(tournament)
    for person in people:
        person.preferred_leagues = preferred_leagues(person)
        person.ranked_wishes = shown_wishes(person)
        person.availability_lines = availability_lines(day_picks(person, whole=whole))
        person.day_strip = _day_strip(person, days, whole)


def where_is(person, local=frozenset()) -> str:
    """Who a waiting application is with, for the row: "Rescue league committee". ``local``: the
    regions the LOC decides (``core.people.approvers.deciding_regions``)."""
    if person.status != Person.Status.APPLIED:
        return ""
    if person.info_asked_at:
        return "Waits for the volunteer's answer"
    if person.chosen_at:
        return "Email not sent yet"
    if sport := routed_sport(person):
        return f"With the {Sport(sport).label} league committee"
    return "With the LOC" if with_loc(person, local) else "With the organizers"


def _said_link(person) -> str:
    """The link under the status, which opens the pop-up where the last message is."""
    if person.open_enquiry:
        return "Read and reply"
    if person.handed_back_at and person.said and not person.info_asked_at:
        return "See reason"
    if person.conversation:
        return "See answer" if person.conversation[-1].get("answer") else "See messages"
    return "See reason" if person.said else ""


def _state(person, local) -> tuple[str, str]:
    """The one status a list shows of an application, with its colour. The rest is in the
    pop-up."""
    if person.retraction_requested_at:
        return "Asked to retract", "danger"
    if notice := getattr(person, "rejection_notice", None):
        skipped = notice.notice_state == NoticeState.SKIPPED
        return ("Email skipped", "mute") if skipped else ("Email not sent", "warn")
    if person.open_enquiry:
        return "Has a question", "warn"
    if getattr(person, "updated", False):
        return "Updated", "warn"
    if person.status != Person.Status.APPLIED:
        return str(person.get_status_display()), "mute"
    if person.info_asked_at:
        return "Question sent", "warn"
    if person.chosen_at:
        return "Email not sent", "warn"
    if routed_sport(person):  # the pop-up says which committee
        return "League approval", "mute"
    if person.handed_back_at:
        return "Handed back", "warn"
    if person.conversation and person.conversation[-1].get("answer"):
        return "Answered", "warn"
    return ("LOC to vet" if with_loc(person, local) else "To vet"), "mute"


def _day_strip(person, days, whole) -> list[tuple]:
    """Each of ``days`` with "on", "part" (some hours) or "off" for ``person``."""
    picks = day_picks(person, whole=whole)
    return [(day, "off" if day not in picks else "part" if picks[day] else "on") for day in days]


def mark_steps(user, tournament, staff, person, *, regions=None, local=None) -> None:
    """Set on ``person`` the steps open to ``user``: ``can_approve`` and the others of
    :data:`STEPS` (``templates/people/_approval_actions.html`` draws them), ``has_steps`` when
    there is any, ``can_send`` (the acceptance email), ``with_whom`` (:func:`where_is`) and
    ``said``, the reasons given for handing back and withdrawing."""
    can = partial(may_move, user, tournament, staff, person, regions=regions)
    person.has_steps = False
    for name, action in STEPS.items():
        allowed = can(action)
        setattr(person, f"can_{name}", allowed)
        person.has_steps = person.has_steps or allowed
    # The dialog of the steps an organizer takes rarely, on an open application.
    person.has_more = person.can_veto and person.can_ask
    person.can_send = person.can_approve and person.chosen_at is not None
    person.with_whom = where_is(person, deciding_regions(tournament) if local is None else local)
    person.said = [
        {
            "back": step.action == A.HAND_BACK,
            "title": _SAID[step.action],
            "who": (step.actor.get_full_name() or step.actor.email) if step.actor else "",
            "seat": _BY_SEAT.get(step.side, ""),
            "at": step.created_at,
            "text": step.note,
        }
        for step in sorted(person.application_decisions.all(), key=lambda step: step.pk)
        if step.action in _SAID and step.note
    ]


def _sees_no_shows(regions, person) -> bool:
    """Whether the viewer reads where ``person`` did not show up before: the organizers and the
    LOC (``regions``), never about themselves."""
    return person.viewer.reads and (person.viewer.organizer or regions() is not None)


def _sees_private(person) -> bool:
    """Whether the viewer also reads of a no-show at a private tournament: organizers, not the
    LOC."""
    return person.viewer.organizer


def _notice_rank(person) -> int:
    """Open notices first, the skipped ones before the rest."""
    notice = person.rejection_notice
    if notice is None:
        return 2
    return 0 if notice.notice_state == NoticeState.SKIPPED else 1


def mark_rows(view, people: list, tab: str) -> None:
    """Set on each of ``people`` (rows of ``core.people.applications.decidable_applications``)
    what the caller reads and does: ``rejection_notice`` (the open one, on the Not accepted tab,
    for the organizers), ``comment_list``, ``may_note`` and the steps open to them
    (:func:`mark_steps`), ``state`` (:func:`_state`), ``said_link`` and
    ``day_strip``, and ``opens_page`` for who may open the person's page. On that tab the open notices come first."""
    from core.calendar.hours import availability_days
    from core.people.applications import shown_wishes

    user, tournament, staff = view.request.user, view.tournament, view.staff
    regions = cache(partial(loc_regions, user, tournament))
    local = deciding_regions(tournament)
    notices = {}
    if tab == "declined":
        for decision in open_rejection_notices(tournament):
            notices.setdefault(decision.person_id, decision)
    load_comments(people)
    load_conversations(people, tournament, staff)
    diets = dict(Person.Diet.choices)
    days, whole = availability_days(tournament), whole_day_hours(tournament)
    for person in people:
        person.diet_words = ", ".join(str(diets.get(value, value)) for value in person.dietary)
        person.ranked_wishes = shown_wishes(person)
        viewer = person.viewer
        person.rejection_notice = notices.get(person.pk) if viewer.organizer else None
        person.comment_list = visible_comments(person, viewer)
        person.may_note = viewer.reads
        # The LOC reads every application, and opens nobody's page.
        person.opens_page = (
            viewer.organizer or committee_decides(staff, person) or committee_reads(staff, person)
        )
        mark_steps(user, tournament, staff, person, regions=regions, local=local)
        person.state = _state(person, local)
        person.said_link = _said_link(person)
        # Who came off the waiting list is settled before a committee sees them.
        person.shows_late = person.applied_late and (viewer.organizer or regions() is not None)
        person.day_strip = _day_strip(person, days, whole)
    mark_history(people, tournament, partial(_sees_no_shows, regions), _sees_private)
    if tab == "declined":
        people.sort(key=_notice_rank)


def _describe(decision) -> str:
    """One line of the decision log: what was done and what became of its e-mail."""
    notes = [f"{decision.get_action_display()}."]
    if decision.note:
        notes.append(decision.note)
    if decision.notice_state:
        notes.append(_NOTICE_NOTES[decision.notice_state])
    return " ".join(notes)


def person_panels(view, person) -> dict:
    """The decider's panels of ``person``'s page: ``approval`` with the decision log, the
    notes the viewer may read and whether a "Not accepted" mail is still open. ``person`` gets
    the steps open to the viewer (:func:`mark_steps`) and what the Accept dialog needs
    (``core.people.applications.add_group_picks``). Empty for someone who does not read this
    application, and for a person who never applied."""
    user, tournament, staff = view.request.user, view.tournament, view.staff
    if person.applied_at is None and person.status == Person.Status.APPROVED:
        return {}
    viewer = viewer_rights(user, tournament, staff, person)
    if not viewer.reads:
        return {}
    decisions = list(person.application_decisions.select_related("actor"))
    for decision in decisions:
        decision.side_name = SEAT_NAMES.get(decision.side, "")
        decision.what = _describe(decision)
    person.viewer = viewer
    person.may_note = True
    mark_steps(user, tournament, staff, person)
    regions = cache(partial(loc_regions, user, tournament))
    mark_history([person], tournament, partial(_sees_no_shows, regions), _sees_private)
    if person.can_approve or person.can_choose or person.can_league:
        add_group_picks(tournament, staff, [person])
    return {
        "approval": {
            "decisions": decisions,
            "comments": visible_comments(person, viewer),
            "open_notice": viewer.organizer
            and any(d.notice_state in OPEN_NOTICES for d in decisions),
        }
    }
