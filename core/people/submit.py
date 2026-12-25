"""Sending a volunteer application, from the volunteer form or through a join link."""

from dataclasses import dataclass
from enum import Enum, auto

from django.db import transaction
from django.utils import timezone

from core.archive import lock_tournament
from core.mail.volunteer_texts import Purpose, address, notify_grant, send_now, volunteer_mail
from core.people.applications import WAITING, record_application
from core.people.approval import accept_sports, make_referee
from core.people.consent import record_answers
from core.people.default_roles import grant_default_roles
from core.people.drafts import delete_draft
from core.people.managers import managers
from core.people.models import Person
from core.people.service import set_status
from core.web.toasts import toast


class State(Enum):
    """What became of an application that was sent."""

    SENT = auto()  # it waits for a decider
    UPDATED = auto()  # from someone already approved: their details were saved
    JOINED = auto()  # approved at once by the join link
    DUPLICATE = auto()  # one waits already: nothing was saved
    STALE = auto()  # it changed since the form was opened: nothing was saved


@dataclass(frozen=True)
class Submission:
    state: State
    person: Person | None = None
    #: They joined at once, and their offer to referee waits: the link does not give that role.
    offer_waits: bool = False

    @property
    def days_kept(self) -> list[str]:
        """The days of an approved referee that the application left as they were."""
        return getattr(self.person, "availability_kept", [])


def submit_application(tournament, user, form, link=None) -> Submission:
    """Record what ``user`` sent with the valid ``form`` (``core.forms.join.ApplicationForm``),
    through the join ``link`` if they followed one, and tell the hosts and the volunteer.

    An application that already waits (a double submit, or one sent or held since the page was
    opened) stays with its deciders: not even a link that approves at once accepts it past a
    hold. Raises :class:`core.people.approval.Rejected` for someone who was declined and
    :class:`core.archive.TournamentArchived`; both save nothing."""
    with transaction.atomic():
        lock_tournament(tournament.pk)
        if tournament.people.filter(user=user, status__in=WAITING).exists():
            return Submission(State.DUPLICATE)
        if not form.check_application(tournament, user):
            return Submission(State.STALE)
        if link is not None and link.approves_at_once:
            return _join_at_once(tournament, user, form, link)
        through = {}
        asked = f"asked to volunteer at {tournament.name}."
        if link is not None:
            through = {
                "leagues": _ranked(*_referee_leagues(form)),
                "referee": link.enlists_referee,
                "join_link": link,
            }
            asked = f"asked to join {tournament.name} through the link {link.label!r}."
        person = record_application(tournament, user, **form.application(), **through)
        record_answers(person, **form.consent_answers())
        if link is None:
            delete_draft(tournament, user)
        if person.status == Person.Status.APPROVED:
            if link is not None:
                # Nothing waits, so the link's sports apply now; its roles do not (organizers
                # give roles).
                person.set_disciplines([*person.discipline_list, *link.join_disciplines])
                person.save(update_fields=["league_type", "disciplines"])
            return Submission(State.UPDATED, person)
        toast(managers(tournament).exclude(pk=user.pk), f"{person.full_name} {asked}")
    # After the commit: sending holds no lock. A held application (found by e-mail) that comes
    # in through the form gets no second mail.
    if link is not None or person.status == Person.Status.APPLIED:
        send_now(
            volunteer_mail(
                tournament, Purpose.APPLICATION_RECEIVED, to=address(person), applicant=person
            )
        )
    return Submission(State.SENT, person)


def _join_at_once(tournament, user, form, link) -> Submission:
    """An auto-approve link: the application is approved with nobody deciding, and the
    link's roles are given, never a committee role. The host who made the link chose this and is
    shown as the granter. They become a referee only when the link names that role; leagues they
    offer to referee otherwise wait for a decider on their page."""
    can, wanted = _referee_leagues(form)
    gives_referee = link.gives_referee
    offer = link.enlists_referee and not gives_referee and bool(can or wanted)
    earlier = (
        tournament.people.filter(user=user, status=Person.Status.APPROVED)
        .values_list("wishes_changed_at", flat=True)
        .first()
    )  # the mark of a re-send no decider has read yet
    person = record_application(
        tournament,
        user,
        **form.application(),
        leagues=_ranked(can, wanted),
        referee=gives_referee or offer,
        join_link=link,
    )
    accept_sports(person, link.join_disciplines)
    set_status(person, Person.Status.APPROVED, by=None)
    # The link's own re-send is nothing to decide; an earlier unread one still is, and so is an
    # offer the link cannot give (stamped after the decision, so it counts as changed).
    waiting = earlier or (timezone.now() if offer else None)
    if person.wishes_changed_at != waiting:
        person.wishes_changed_at = waiting
        person.save(update_fields=["wishes_changed_at"])
    given = []
    if gives_referee:
        # The form requires a league whenever it asks: none means the tournament has no Soccer
        # league to pick, so every one it gets, as on approval.
        given = make_referee(
            person, can or None, wanted if can else None, by=link.created_by, actor=user
        )
    given += grant_default_roles(
        None,  # one mail names every role: sent below
        person,
        granted_by=link.created_by,
        reason=f"joined through the auto-approve join link {link.label!r}",
        roles=list(link.roles.all()),
        skip_committee=True,
    )
    if given and address(person):
        notify_grant(person, tournament, given)
    record_answers(person, **form.consent_answers())
    name = f"{form.cleaned_data['first_name']} {form.cleaned_data['last_name']}"
    what = "a referee" if gives_referee else "a volunteer"
    toast(managers(tournament).exclude(pk=user.pk), f"{name} joined {tournament.name} as {what}.")
    return Submission(State.JOINED, person, offer_waits=offer)


def _referee_leagues(form) -> tuple[list, list]:
    """The leagues picked on the referee card: those they can referee and those they want."""
    data = form.cleaned_data
    return list(data.get("leagues", [])), list(data.get("wanted_leagues", []))


def _ranked(can, wanted) -> list:
    """The wanted leagues first, then the ones they only can referee."""
    return [*wanted, *(league for league in can if league not in wanted)]
