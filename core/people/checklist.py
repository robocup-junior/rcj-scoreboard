"""A volunteer's checklist: what the tournament needs from them, step by step (issue #690).

``STEPS`` is the list, in the order the page shows it. A step says what it unlocks, whether the
volunteer has to do it, and how to tell its state for one volunteer. A later feature adds its
step here (consent, accommodation, training); the page and the question form ("Ask a question
about this") need no change for it.

A step a volunteer may skip (a bed, when they need none) is not ``required``.

A step that only warns when it is missing (nothing stops a volunteer without a T-shirt size) is
still ``required``: the volunteer sees it as something to do, not as a choice.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.utils.formats import date_format

from core.models import tournament_tz
from core.people.accommodation import has_proof, request_of
from core.people.accommodation_models import AccommodationRequest
from core.people.consent import confirmed_current, current_notice
from core.people.drafts import draft_for
from core.people.models import Person
from core.people.registration import asked_or_added, offered, state_of
from core.people.registration_models import RegistrationCase

DONE = "done"
TODO = "todo"
WAITING = "waiting"
CLOSED = "closed"

#: The words and the pill of each state.
STATE_LABELS = {DONE: "done", TODO: "to do", WAITING: "waiting", CLOSED: "not accepted"}
STATE_TONES = {DONE: "ok", TODO: "warn", WAITING: "mute", CLOSED: "danger"}

BedState = AccommodationRequest.State


@dataclass(frozen=True)
class State:
    """Where one volunteer stands on one step. ``action`` names the page (a route) that does
    the step, with the words of its link."""

    state: str
    detail: str
    action: tuple[str, str] | None = None


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    #: What the volunteer gets once the step is done.
    unlocks: str
    #: ``(tournament, user, person)`` → the step's state. ``person`` is None before they applied.
    state: Callable
    required: bool = True
    #: ``tournament`` → whether the tournament has this step at all.
    applies: Callable = lambda tournament: True
    #: ``person`` (None before they applied) → whether this volunteer has the step.
    shown: Callable = lambda person: True


def _day(tournament, moment) -> str:
    return date_format(moment.astimezone(tournament_tz(tournament)), "j M Y")


def _application(tournament, user, person) -> State:
    form = ("tournament:volunteer_form", "Open the volunteer form")
    if person is not None:
        sent = f"Sent on {_day(tournament, person.applied_at)}." if person.applied_at else "Sent."
        return State(DONE, sent, ("tournament:volunteer_form", "See your application"))
    if draft_for(tournament, user) is not None:
        return State(TODO, "You have a draft that is not sent yet.", form)
    return State(TODO, "Say how you would like to help.", form)


def _privacy(tournament, user, person) -> State:
    if person is None:
        form = ("tournament:volunteer_form", "Open the volunteer form")
        return State(TODO, "You confirm it when you send the volunteer form.", form)
    if confirmed_current(person, current_notice(tournament)):
        confirmed = f"Confirmed on {_day(tournament, person.privacy_notice_at)}."
        return State(DONE, confirmed, ("tournament:volunteer_data", "See your data"))
    confirm = ("tournament:volunteer_data", "Read and confirm")
    if person.privacy_notice_id is None:
        return State(TODO, "You have not confirmed it yet.", confirm)
    changed = f"It changed since you confirmed it on {_day(tournament, person.privacy_notice_at)}."
    return State(TODO, changed, confirm)


def _accepted(tournament, user, person) -> State:
    if person is None:
        return State(WAITING, "Send your application first.")
    if person.status == Person.Status.APPROVED:
        on = f" on {_day(tournament, person.decided_at)}" if person.decided_at else ""
        return State(DONE, f"Accepted{on}.")
    if person.status == Person.Status.DECLINED:
        return State(CLOSED, "Your application was not accepted.")
    return State(WAITING, "The organizers have not decided yet.")


def _cvent(tournament, user, person) -> State:
    if person.status == Person.Status.DECLINED:
        return State(CLOSED, "Your application was not accepted.")
    if person.status != Person.Status.APPROVED:
        return State(WAITING, "Once you are accepted, the organizers register you in Cvent.")
    if state_of(person) == RegistrationCase.State.REGISTERED:
        at = person.registration.registered_at
        return State(DONE, f"Registered on {_day(tournament, at)}." if at else "Registered.")
    return State(WAITING, "The organizers register you in Cvent.")


def _accommodation(tournament, user, person) -> State:
    page = "tournament:volunteer_accommodation"
    if person is not None and person.status == Person.Status.DECLINED:
        return State(CLOSED, "Your application was not accepted.")
    if person is None or person.status != Person.Status.APPROVED:
        return State(WAITING, "Once you are accepted, you can ask for a bed.")
    request = request_of(person)
    if request is None:
        return State(TODO, "Ask for a bed if you need one.", (page, "Ask for a bed"))
    if request.state == BedState.DECLINED:
        return State(CLOSED, request.decision_note or "Your request for a bed was declined.")
    if request.state == BedState.CONFIRMED:
        return State(DONE, "Your bed is confirmed.")
    if request.state == BedState.REWORK:
        sent_back = request.decision_note or "The organizers sent your request back."
        return State(TODO, sent_back, (page, "Change your request"))
    if not has_proof(request):
        return State(TODO, "Your proof of travel is missing.", (page, "Add your proof"))
    return State(WAITING, "The organizers confirm your bed.")


def _tshirt(tournament, user, person) -> State:
    form = ("tournament:volunteer_form", "Choose your size")
    if person is None:
        return State(TODO, "You choose your size on the volunteer form.", form)
    if person.tshirt_size:
        return State(DONE, f"Size {person.get_tshirt_size_display()}.")
    return State(TODO, "Choose your size on the volunteer form.", form)


STEPS: tuple[Step, ...] = (
    Step("application", "Send your application", "The organizers can decide.", _application),
    Step(
        "privacy",
        "Privacy notice",
        "You know how your data is used. Nothing else depends on it.",
        _privacy,
        applies=lambda tournament: current_notice(tournament) is not None,
    ),
    Step("accepted", "Get accepted", "All further steps.", _accepted),
    Step(
        "cvent",
        "Cvent system registration",
        "Your RoboCup registration, which may be free for accepted volunteers.",
        _cvent,
        applies=offered,
        shown=lambda person: person is not None and asked_or_added(person),
    ),
    Step(
        "accommodation",
        "Accommodation",
        "A bed on the nights you need one.",
        _accommodation,
        required=False,
        applies=lambda tournament: tournament.accommodation_enabled,
    ),
    Step(
        "tshirt",
        "T-shirt size",
        "A T-shirt in your size.",
        _tshirt,
        applies=lambda tournament: tournament.tshirts_enabled,
    ),
)


def steps_for(tournament) -> list[Step]:
    """The steps ``tournament`` has."""
    return [step for step in STEPS if step.applies(tournament)]


def step_label(tournament, key: str) -> str:
    """The label of the step ``key``; "" for a key that is no step of ``tournament``."""
    return next((step.label for step in steps_for(tournament) if step.key == key), "")


def checklist(tournament, user) -> list[dict]:
    """``user``'s checklist in ``tournament``: one row per step with its state."""
    person = tournament.people.filter(user=user).first()
    rows = []
    for step in steps_for(tournament):
        if not step.shown(person):
            continue
        state = step.state(tournament, user, person)
        rows.append(
            {
                "step": step,
                "state": state.state,
                "state_label": STATE_LABELS[state.state],
                "tone": STATE_TONES[state.state],
                "detail": state.detail,
                "action": state.action,
            }
        )
    return rows
