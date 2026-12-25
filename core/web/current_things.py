"""What a person has going on: their volunteer applications in tournaments that are not over."""

from datetime import datetime

from django.urls import reverse
from django.utils.translation import gettext, ngettext, pgettext

from core.models import tournament_tz
from core.people.applications import UNDECIDED
from core.people.checklist import TODO, checklist
from core.people.models import Person
from core.people.names import shown_role_label
from core.web.landing import tournament_status


def is_over(tournament) -> bool:
    """Archived, or past on the tournament's own calendar."""
    today = datetime.now(tournament_tz(tournament)).date()
    return tournament.is_archived or tournament_status(tournament, today)[0] == "past"


def current_applications(user) -> list[Person]:
    """The applications of ``user`` that wait or were accepted, in tournaments that are not
    over, soonest first. Someone an organizer added by hand did not apply."""
    if not user.is_authenticated:
        return []
    people = (
        user.person_records.filter(
            status__in=(*UNDECIDED, Person.Status.APPROVED),
            applied_at__isnull=False,
            tournament__is_archived=False,
        )
        .select_related("tournament")
        .order_by("tournament__start_date", "tournament__name")
    )
    return [person for person in people if not is_over(person.tournament)]


def volunteer_page_url(tournament) -> str:
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def todo_badge(person) -> dict:
    """The badge of ``person``, who has an account: how many steps of their checklist are left to
    do. A step that is not required (a bed nobody asked for) does not count."""
    rows = checklist(person.tournament, person.user)
    count = sum(row["state"] == TODO and row["required"] for row in rows)
    label = (
        ngettext("%(count)s thing to do", "%(count)s things to do", count) % {"count": count}
        if count
        else gettext("Nothing to do")
    )
    url = volunteer_page_url(person.tournament)
    return {"url": url, "label": label, "tone": "warn" if count else "ok"}


def application_state(person) -> str:
    """The state of ``person``'s application in words, with their roles once accepted."""
    if person.status == Person.Status.WAITLISTED:
        return pgettext("volunteer application", "On the waiting list")
    if person.status != Person.Status.APPROVED:
        return pgettext("volunteer application", "Waiting for a decision")
    roles = ", ".join(
        shown_role_label(assignment.role, person.tournament)
        for assignment in person.assignments.select_related("role__league")
    )
    if roles:
        return gettext("Accepted as %(roles)s") % {"roles": roles}
    return pgettext("volunteer application", "Accepted")
