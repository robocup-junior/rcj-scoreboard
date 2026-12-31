"""An email someone writes to volunteers by hand (Email volunteers): who may write one, to whom,
and what it fills in. The automatic emails of the volunteer flow are ``core.mail.volunteer_texts``.

Organizers, execs and the LOC write to every volunteer of the tournament, and a league
committee to those who were sent to its league or are in it. Whoever has a role that emails
volunteers (``Role.emails_volunteers``) writes to the accepted ones; other judges, referees and
volunteers write to nobody. Someone who was not accepted or withdrew is written to by organizers, execs and the
LOC only, in an email to them alone.
"""

import hashlib
import re
import time
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import get_connection
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import get_text_list

from core.archive import lock_tournament
from core.i18n.content import main_language
from core.mail.models import Mailing, MailTemplate, OutboundEmail
from core.mail.views import send_outbound_email
from core.mail.volunteer_texts import compose, queue
from core.people.accommodation import UNANSWERED
from core.people.accommodation_models import AccommodationRequest
from core.people.approvers import is_exec, on_loc, viewer_rights
from core.people.groups import group_label
from core.people.models import Person, RoleAssignment, share_leagues
from core.people.names import shown_role_label
from core.people.registration import case_rows, works_cases
from core.people.wish_groups import preferred_leagues
from core.roles import Cap, Sport
from core.scopes import staff_snapshot

Status = OutboundEmail.Status
PURPOSE = MailTemplate.Purpose.VOLUNTEER_MESSAGE
ACCEPTED, WAITING, WAITLIST = "Accepted", "Waiting for a decision", "Waiting list"
#: The league committee accepted them, and the acceptance email is still to be sent.
NOT_TOLD = "Accepted, not told yet"
REFUSED, WITHDREW = "Not accepted", "Withdrawn"
#: What an email to volunteers can fill in, with the words the page says beside each.
VALUES = {
    "first_name": "their first name",
    "last_name": "their last name",
    "league_name": "their league, or while they wait the leagues they prefer",
    "role_names": "their roles",
    "tournament_name": "the tournament",
    "my_page_url": "the link to their volunteer page",
}
_VALUE = re.compile(r"\$\{(\w+)\}")
_STATUSES = (Person.Status.APPROVED, Person.Status.APPLIED, Person.Status.WAITLISTED)
#: Where the application ended: these get an email of their own, never one to a group.
CLOSED = {Person.Status.DECLINED: REFUSED, Person.Status.WITHDRAWN: WITHDREW}
ONE_BY_ONE = "Email someone who was not accepted or withdrew on their own: pick only them."


def committee_sports(staff) -> list[str]:
    return [sport.value for sport in Sport if Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport)]


def emails_by_role(user, tournament) -> bool:
    """Whether a role of ``user`` lets them email volunteers (``Role.emails_volunteers``)."""
    return RoleAssignment.objects.filter(
        person__user=user,
        person__tournament=tournament,
        person__status=Person.Status.APPROVED,
        role__emails_volunteers=True,
    ).exists()


def writes_to_volunteers(user, tournament, staff) -> bool:
    return bool(
        is_exec(staff)
        or committee_sports(staff)
        or on_loc(user, tournament)
        or emails_by_role(user, tournament)
    )


def is_closed(person) -> bool:
    return person.status in CLOSED


def reachable(user, tournament, staff) -> list[Person]:
    """The volunteers ``user`` may write to, by name, each with ``standing``: where they are in
    the application. A league committee gets those sent to a league of its
    sport or placed in one: a wish or a discipline of someone without a league is not enough.
    Those not accepted or withdrawn (:func:`is_closed`) come last."""
    everyone = is_exec(staff) or on_loc(user, tournament)
    sports = committee_sports(staff)
    accepted = not everyone and emails_by_role(user, tournament)
    statuses = (*_STATUSES, *CLOSED) if everyone else _STATUSES
    people = share_leagues(
        tournament.people.filter(status__in=statuses)
        .filter(Q(user__isnull=False) | ~Q(email=""))
        .select_related("user", "group_league")
        .prefetch_related("assignments__role__league")
        .order_by("last_name", "first_name", "pk"),
        tournament,
    )
    found = []
    for person in people:
        if person.user_id == user.pk:
            continue
        if not everyone and not (accepted and person.status == Person.Status.APPROVED):
            if person.status == Person.Status.WAITLISTED or not person.group_league_id:
                continue
            if person.group_league.league_type not in sports:
                continue
            if not viewer_rights(user, tournament, staff, person, regions=lambda: None).reads:
                continue
        if is_closed(person):
            person.standing = CLOSED[person.status]
        elif person.status == Person.Status.WAITLISTED:
            person.standing = WAITLIST
        elif person.status == Person.Status.APPROVED:
            person.standing = ACCEPTED
        elif person.chosen_at:
            person.standing = NOT_TOLD
        else:
            person.standing = WAITING
        found.append(person)
    return sorted(found, key=is_closed)


def quick_groups(user, tournament, staff, people) -> list[dict]:
    """The groups one click picks: ``{"label", "ids"}``, without the empty ones. Registration is
    the organizers' to see, and beds are theirs and the LOC's."""
    here = {person.pk for person in people if not is_closed(person)}
    groups = [
        (label, [p.pk for p in people if p.standing == label])
        for label in (ACCEPTED, NOT_TOLD, WAITING, WAITLIST)
    ]
    groups.append(
        (
            "Accepted, no role yet",
            [p.pk for p in people if p.standing == ACCEPTED and not p.assignments.all()],
        )
    )
    if works_cases(staff, tournament):
        open_cases = [row.person.pk for row in case_rows(tournament) if not row.settled]
        groups.append(("Not registered yet", open_cases))
    if tournament.accommodation_enabled and (is_exec(staff) or on_loc(user, tournament)):
        State = AccommodationRequest.State
        beds = dict(
            AccommodationRequest.objects.filter(person__in=here).values_list("person_id", "state")
        )
        for label, states in (
            ("Accommodation form not answered", UNANSWERED),
            ("Bed to confirm", (State.ASKED,)),
            ("Bed confirmed", (State.CONFIRMED,)),
        ):
            groups.append((label, [pk for pk, state in beds.items() if state in states]))
    kept = ((label, [pk for pk in ids if pk in here]) for label, ids in groups)
    return [{"label": label, "ids": ids} for label, ids in kept if ids]


def unknown_values(*texts) -> list[str]:
    """The ``${values}`` in ``texts`` that an email to volunteers cannot fill in."""
    names = (name for text in texts for name in _VALUE.findall(text or ""))
    return [name for name in dict.fromkeys(names) if name not in VALUES]


def values_for(person) -> dict[str, str]:
    """What the email to ``person`` says for the values that differ by volunteer. A league they
    were sent to is not named before they are accepted."""
    if person.status == Person.Status.APPROVED:
        league = group_label(person)
        roles = [shown_role_label(a.role, person.tournament) for a in person.assignments.all()]
    else:
        league, roles = get_text_list([str(x) for x in preferred_leagues(person)], "and"), []
    return {"league_name": league, "role_names": get_text_list([str(r) for r in roles], "and")}


_NAMES = ("first_name", "last_name")


def without_value(people, *texts) -> dict[str, int]:
    """``{value: how many of ``people`` have none}`` for the values ``texts`` use."""
    used = {name for text in texts for name in _VALUE.findall(text or "")}
    counts = {}
    details = [
        {name: getattr(person, name).strip() for name in _NAMES} | values_for(person)
        for person in people
    ]
    for name in (*_NAMES, "league_name", "role_names"):
        if name in used and (count := sum(not values[name] for values in details)):
            counts[name] = count
    return counts


def written(person, subject: str, html: str, *, key: str | None = None) -> OutboundEmail:
    """The unsaved email to ``person``."""
    tournament = person.tournament
    return compose(
        tournament,
        PURPOSE,
        reader=person,
        applicant=person,
        subject=subject,
        html=html,
        language=main_language(tournament),
        dedupe_key=f"volunteer-message:{key}:{person.pk}" if key else None,
        **values_for(person),
    )


def drop_reason(row) -> str:
    """Why the hand-written email ``row`` must not go out any more; empty when it may. Between
    writing and sending, the application can be deleted, withdrawn or not accepted. The reason
    says nothing of which: a committee reads it under Outgoing messages."""
    status = Person.objects.filter(pk=row.person_id).values_list("status", flat=True).first()
    meant = row.payload.get("closed")  # written to them as someone whose application had ended
    if status in _STATUSES or (status and status == meant):
        return ""
    return "This volunteer can no longer be emailed."


@dataclass
class Sent:
    """What became of one send."""

    sent: int = 0
    waiting: int = 0  # the notifier sends them in a moment
    before: int = 0  # they got this very email already
    left_out: int = 0  # no longer someone the sender may write to
    failed: list[Person] = field(default_factory=list)


def _claim(row) -> bool:
    """Take ``row`` for this request; False when a notifier pass has it already."""
    now = timezone.now()
    row.status, row.claimed_at, row.attempts = Status.SENDING, now, 1
    return bool(
        OutboundEmail.objects.filter(pk=row.pk, status=Status.QUEUED).update(
            status=row.status, claimed_at=now, attempts=1
        )
    )


def _rows(ids, tournament_id, *, subject, html, key, by, result) -> list[OutboundEmail]:
    """The rows this send has to deliver, saved under the tournament lock with what the sender may
    do read again: so a second submit waits here and finds the rows of the first. A row that failed
    goes out again."""
    with transaction.atomic():
        tournament = lock_tournament(tournament_id)
        staff = staff_snapshot(by, tournament)
        people = {
            person.pk: person for person in reachable(by, tournament, staff) if person.pk in ids
        }
        if len(set(ids)) > 1:
            people = {pk: person for pk, person in people.items() if not is_closed(person)}
        result.left_out = len(set(ids) - set(people))
        # The text is part of the key: an email edited after it was sent is another one.
        text = hashlib.sha256(f"{subject}\n{html}".encode()).hexdigest()[:16]
        emails = {
            person.pk: written(person, subject, html, key=f"{key}:{text}")
            for person in people.values()
        }
        earlier = {
            row.dedupe_key: row
            for row in OutboundEmail.objects.filter(
                dedupe_key__in=[row.dedupe_key for row in emails.values()]
            )
        }
        # A committee reads what it sent under Outgoing messages, by the sport on the row.
        sports = [] if is_exec(staff) else committee_sports(staff)
        rows, mailing = [], None
        for pk, row in emails.items():
            person = people[pk]
            if old := earlier.get(row.dedupe_key):
                if old.status == Status.ERROR:
                    old.status, old.to_email, old.person = Status.QUEUED, row.to_email, person
                    old.save(update_fields=["status", "to_email"])
                    old.record_event("retry")
                    rows.append(old)
                elif old.status in (Status.QUEUED, Status.SENDING):
                    result.waiting += 1
                elif old.status == Status.DROPPED:
                    result.left_out += 1
                else:
                    result.before += 1
                continue
            mailing = mailing or Mailing.objects.create(
                tournament=tournament,
                subject=subject,
                html_body=html,
                purpose=PURPOSE,
                fixed=True,
                fixed_recipients=[],
                status=Mailing.Status.SENT,
                created_by=by,
            )
            row.mailing = mailing
            if is_closed(person):
                row.payload = {"closed": person.status}
            if person.group_league_id and person.group_league.league_type in sports:
                row.sport = person.group_league.league_type
            if queue(row):
                rows.append(row)
            else:
                result.left_out += 1
        return rows


def send(ids, tournament, *, subject: str, html: str, key: str, by) -> Sent:
    """Send the email to the volunteers ``ids`` whom ``by`` may still write to. ``key`` names this
    one send, so a second click sends nothing twice. What the request has no time for stays queued
    and the notifier sends it. Raises ``TournamentArchived``."""
    result = Sent()
    rows = _rows(ids, tournament.pk, subject=subject, html=html, key=key, by=by, result=result)
    deadline = time.monotonic() + settings.MAIL_BATCH_SECONDS
    connection = get_connection()
    try:
        for row in rows:
            if time.monotonic() >= deadline or not _claim(row):
                result.waiting += 1
                continue
            if reason := drop_reason(row):
                row.status = Status.DROPPED
                OutboundEmail.objects.filter(pk=row.pk).update(status=row.status, reason=reason)
                result.left_out += 1
                continue
            send_outbound_email(row, connection=connection)
            if row.status == Status.SENT:
                OutboundEmail.objects.filter(pk=row.pk).update(sent_at=timezone.now())
                result.sent += 1
            elif row.status == Status.DROPPED:
                result.left_out += 1
            else:
                result.failed.append(row.person)
    finally:
        connection.close()
    return result
