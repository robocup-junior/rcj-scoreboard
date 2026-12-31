"""A volunteer's checklist: what the tournament needs from them, step by step (issue #690).

``STEPS`` is the list, in the order the page shows it. A step says what it unlocks, whether the
volunteer has to do it, and how to tell its state for one volunteer. A later feature adds its
step here (consent, accommodation, training); the page and the question form ("Ask a question
about this") need no change for it.

A step a volunteer may skip (a bed, when they need none) is not ``required``. Once they asked for a
bed it is: the organizers wait for the proof of travel or the changed request.

A step that only warns when it is missing (nothing stops a volunteer without a T-shirt size) is
still ``required``: the volunteer sees it as something to do, not as a choice.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.urls import reverse
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext, pgettext_lazy

from core.models import tournament_tz
from core.people.accommodation import awaits_registration, request_of
from core.people.accommodation_models import AccommodationRequest
from core.people.consent import confirmed_current, current_notice
from core.people.drafts import draft_for
from core.people.models import Person
from core.people.registration import (
    asks_team_for_letter,
    due_on,
    letter_waits,
    local_volunteer,
    offered,
    state_of,
)
from core.people.registration_models import RegistrationCase
from core.people.visa_letters import organizers_send, own_letter

DONE = "done"
TODO = "todo"
WAITING = "waiting"
CLOSED = "closed"
#: Not given, and the volunteer can no longer give it here.
MISSING = "missing"

#: The words and the pill of each state.
STATE_LABELS = {
    DONE: pgettext_lazy("checklist step", "done"),
    TODO: pgettext_lazy("checklist step", "to do"),
    WAITING: pgettext_lazy("checklist step", "waiting"),
    CLOSED: pgettext_lazy("checklist step", "not accepted"),
    MISSING: pgettext_lazy("checklist step", "not given"),
}
STATE_TONES = {DONE: "ok", TODO: "warn", WAITING: "mute", CLOSED: "danger", MISSING: "mute"}

BedState = AccommodationRequest.State


@dataclass(frozen=True)
class State:
    """Where one volunteer stands on one step. ``action`` is the address where the step is done
    (a section of the volunteer page, or a page of its own), with the words of its link."""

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
    #: ``person`` (None before they applied) → whether they have to do it.
    required: Callable = lambda person: True
    #: ``tournament`` → whether the tournament has this step at all.
    applies: Callable = lambda tournament: True
    #: ``person`` (None before they applied) → whether this volunteer has the step.
    shown: Callable = lambda person: True


def _day(tournament, moment) -> str:
    return date_format(moment.astimezone(tournament_tz(tournament)), "SHORT_DATE_FORMAT")


def _moment(tournament, moment) -> str:
    """``moment`` as a day and a time that name the tournament's zone."""
    local = moment.astimezone(tournament_tz(tournament))
    return date_format(local, pgettext("date format", "j M Y, H:i T"))


def _page(tournament, section="", route="tournament:volunteer_form") -> str:
    """The volunteer page of ``tournament`` (or ``route``), at ``section``."""
    url = reverse(route, kwargs={"slug": tournament.slug})
    return f"{url}#{section}" if section else url


def _application(tournament, user, person) -> State:
    form = (_page(tournament), _("Open the volunteer form"))
    if person is not None:
        sent = (
            _("Sent on %(day)s.") % {"day": _day(tournament, person.applied_at)}
            if person.applied_at
            else _("Sent.")
        )
        return State(DONE, sent)
    if draft_for(tournament, user) is not None:
        return State(TODO, _("You have a draft that is not sent yet."), form)
    return State(TODO, _("Say how you would like to help."), form)


def _privacy(tournament, user, person) -> State:
    if person is None:
        form = (_page(tournament), _("Open the volunteer form"))
        when = _("You confirm it when you send the volunteer form.")
        return State(TODO, when, form)
    data = _page(tournament, route="tournament:volunteer_data")
    if confirmed_current(person, current_notice(tournament)):
        day = _day(tournament, person.privacy_notice_at)
        confirmed = _("Confirmed on %(day)s.") % {"day": day}
        return State(DONE, confirmed, (data, _("See your data")))
    confirm = (data, _("Read and confirm"))
    if person.privacy_notice_id is None:
        return State(TODO, _("You have not confirmed it yet."), confirm)
    day = _day(tournament, person.privacy_notice_at)
    changed = _("It changed since you confirmed it on %(day)s.") % {"day": day}
    return State(TODO, changed, confirm)


def _accepted(tournament, user, person) -> State:
    if person is None:
        return State(WAITING, _("Send your application first."))
    if person.status == Person.Status.APPROVED:
        if not person.decided_at:
            return State(DONE, _("Accepted."))
        day = _day(tournament, person.decided_at)
        return State(DONE, _("Accepted on %(day)s.") % {"day": day})
    if person.status == Person.Status.DECLINED:
        return State(CLOSED, _("Your application was not accepted."))
    if person.status == Person.Status.WITHDRAWN:
        return State(CLOSED, _("The application was withdrawn."))
    if person.info_asked_at:
        page = (_page(tournament, "question"), _("Answer the question"))
        return State(TODO, _("The organizers have a question."), page)
    if person.status == Person.Status.WAITLISTED:
        since = _("You have been on the waiting list since %(day)s.") % {
            "day": _moment(tournament, person.decided_at)
        }
        return State(WAITING, f"{since} {_('We write to you if a place opens.')}")
    return State(WAITING, _("The organizers have not decided yet."))


def _cvent(tournament, user, person) -> State:
    if person is not None and person.status in (Person.Status.DECLINED, Person.Status.WITHDRAWN):
        return State(CLOSED, _("Your application was not accepted."))
    if person is None or person.status != Person.Status.APPROVED:
        return State(WAITING, _("You register once you are accepted."))
    state = state_of(person)
    if state == RegistrationCase.State.NOT_NEEDED:
        if person.travelling_with_team:
            return State(DONE, _("You register with your team."))
        if local_volunteer(person):
            return State(DONE, _("You don't need to register: only international volunteers do."))
        return State(DONE, _("You don't need to register."))
    if state == RegistrationCase.State.REGISTERED:
        at = person.registration.registered_at
        if not at:
            return State(DONE, _("Registered."))
        return State(DONE, _("Registered on %(day)s.") % {"day": _day(tournament, at)})
    if state == RegistrationCase.State.SENT:
        due = due_on(person)
        by = _(" Please register by %(day)s.") % {"day": date_format(due)} if due else ""
        return State(TODO, _("Register with the link in the email from Cvent.") + by)
    if state == RegistrationCase.State.PROBLEM:
        return State(WAITING, _("The organizers are checking your registration."))
    return State(WAITING, _("You will get an email from Cvent with a link to register."))


def _visa_letter(tournament, user, person) -> State:
    letter = own_letter(person)
    if letter is not None:
        address = reverse(
            "tournament:visa_letter_file",
            kwargs={"slug": tournament.slug, "file_pk": letter.pk},
        )
        return State(DONE, _("Your letter is ready."), (address, _("Download the letter")))
    if person.status in (Person.Status.DECLINED, Person.Status.WITHDRAWN):
        return State(CLOSED, _("Your application was not accepted."))
    if person.status != Person.Status.APPROVED:
        return State(WAITING, _("You asked for one. It is sent once you are accepted."))
    if organizers_send(tournament):
        return State(WAITING, _("The organizers send it. We write to you when it is ready."))
    if asks_team_for_letter(person):
        return State(TODO, _("Ask for it through your team's registration."))
    state = state_of(person)
    if state == RegistrationCase.State.NOT_NEEDED:
        return State(WAITING, _("You don't register in Cvent, so ask the organizers about it."))
    if state == RegistrationCase.State.REGISTERED:
        if letter_waits(person):
            return State(WAITING, _("The organizers still pass your request on to Cvent."))
        return State(WAITING, _("Requested. Cvent sends it by email."))
    return State(
        WAITING,
        _("You asked for one. Cvent sends it after the organizers have registered you there."),
    )


def _accommodation(tournament, user, person) -> State:
    page = _page(tournament, route="tournament:volunteer_accommodation")
    if person is not None and person.status in (Person.Status.DECLINED, Person.Status.WITHDRAWN):
        return State(CLOSED, _("Your application was not accepted."))
    if person is None or person.status != Person.Status.APPROVED:
        return State(WAITING, _("Once you are accepted, you get a separate form for it."))
    request = request_of(person)
    if request is None:
        return State(WAITING, _("We write to you when the accommodation form is open."))
    link = (page, _("Open the accommodation form"))
    if request.state in (BedState.FORM, BedState.REWORK):
        sent_back = request.state == BedState.REWORK and request.decision_note
        by = (
            _("Fill in the accommodation form by %(day)s.") % {"day": date_format(request.due_on)}
            if request.due_on
            else _("Fill in the accommodation form.")
        )
        if awaits_registration(person):
            first = _("Your Cvent registration must be complete before we can confirm your bed.")
            return State(TODO, f"{sent_back or by} {first}", link)
        return State(TODO, sent_back or by, link)
    if request.state == BedState.NOT_NEEDED:
        return State(DONE, _("You need no bed from us."), link)
    if request.state == BedState.DECLINED:
        return State(CLOSED, request.decision_note or _("We can't offer you a volunteer bed."))
    if request.state == BedState.CONFIRMED:
        return State(DONE, _("Your bed is confirmed."), link)
    if request.state == BedState.WAITLISTED:
        since = _("On the waiting list for a bed since %(day)s.") % {
            "day": _moment(tournament, request.decided_at)
        }
        return State(WAITING, f"{since} {_('We write to you if one becomes free.')}", link)
    if awaits_registration(person):
        return State(
            WAITING,
            _(
                "We have your answer, but your Cvent registration must be complete before we can "
                "confirm your bed."
            ),
            link,
        )
    return State(WAITING, _("The organizers confirm your bed."), link)


def _tshirt(tournament, user, person) -> State:
    form = (_page(tournament, "about-you"), _("Choose your size"))
    if person is None:
        return State(TODO, _("You choose your size on the volunteer form."), form)
    if person.tshirt_size:
        return State(DONE, _("Size %(size)s.") % {"size": person.get_tshirt_size_display()})
    # The form closes with the requests, except for referees; there is none beside the slot
    # manager (VolunteerFormView).
    if tournament.uses_slot_manager or not (
        tournament.accepts_volunteer_requests
        or (person.status == Person.Status.APPROVED and tournament.referees.filter(person=person))
    ):
        return State(MISSING, _("The form is closed. Tell the organizers your size."))
    return State(TODO, _("Choose your size on the volunteer form."), form)


STEPS: tuple[Step, ...] = (
    Step(
        "application",
        _("Send your application"),
        _("The organizers can decide."),
        _application,
    ),
    Step(
        "privacy",
        _("Privacy notice"),
        _("You know how your data is used. Nothing else depends on it."),
        _privacy,
        applies=lambda tournament: current_notice(tournament) is not None,
    ),
    Step("accepted", _("Get accepted"), _("All further steps."), _accepted),
    Step(
        "cvent",
        _("Registration"),
        _("Your RoboCup registration."),
        _cvent,
        applies=offered,
    ),
    Step(
        "visa_letter",
        _("Visa letter"),
        _("Your visa application, if you need one."),
        _visa_letter,
        required=lambda person: False,
        applies=lambda tournament: tournament.visa_letters_offered,
        shown=lambda person: (
            person is not None and (person.visa_letter or own_letter(person) is not None)
        ),
    ),
    Step(
        "accommodation",
        _("Accommodation"),
        _("A bed on the nights you need one."),
        _accommodation,
        applies=lambda tournament: tournament.accommodation_enabled,
        shown=lambda person: (
            person is not None and (person.accommodation_support or request_of(person) is not None)
        ),
    ),
    Step(
        "tshirt",
        _("T-shirt size"),
        _("A T-shirt in your size."),
        _tshirt,
        applies=lambda tournament: tournament.tshirts_enabled,
    ),
)


def steps_for(tournament) -> list[Step]:
    """The steps ``tournament`` has."""
    return [step for step in STEPS if step.applies(tournament)]


def step_label(tournament, key: str) -> str:
    """The label of the step ``key``; "" for a key that is no step of ``tournament``."""
    return next((str(step.label) for step in steps_for(tournament) if step.key == key), "")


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
                "required": step.required(person),
                "state": state.state,
                "state_label": STATE_LABELS[state.state],
                "tone": STATE_TONES[state.state],
                "detail": state.detail,
                "action": state.action,
            }
        )
    return rows
