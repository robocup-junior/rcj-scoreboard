"""What a person has going on: their volunteer applications in tournaments that are not over."""

from dataclasses import dataclass
from datetime import datetime

from django.urls import reverse
from django.utils.translation import gettext, ngettext, pgettext

from core.models import tournament_tz
from core.people.applications import UNDECIDED
from core.people.checklist import TODO, checklist
from core.people.models import Person
from core.people.names import shown_role_label
from core.teams.contacts import linked_teams
from core.web.landing import tournament_status


@dataclass(frozen=True)
class CurrentThing:
    """One thing of a person: the tournament, its page, and the page's state for this person."""

    tournament: object
    url: str
    #: "application" or "team".
    kind: str
    person: Person | None = None


def is_over(tournament) -> bool:
    """Archived, or past on the tournament's own calendar."""
    today = datetime.now(tournament_tz(tournament)).date()
    return tournament.is_archived or tournament_status(tournament, today)[0] == "past"


def current_applications(user) -> list[CurrentThing]:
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
    return [
        CurrentThing(p.tournament, volunteer_page_url(p.tournament), "application", p)
        for p in people
        if not is_over(p.tournament)
    ]


def current_things(user) -> list[CurrentThing]:
    """Everything ``user`` has going on: their applications, then their teams."""
    from documents.portal import portal_url

    if not user.is_authenticated:
        return []
    teams = linked_teams(user).order_by("league__tournament__start_date", "name")
    return current_applications(user) + [
        CurrentThing(tournament, portal_url(team, tournament), "team")
        for team in teams
        if not is_over(tournament := team.league.tournament)
    ]


def volunteer_page_url(tournament) -> str:
    return reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})


def todo_badge(thing, user) -> dict:
    """The badge of an application: how many steps of its checklist are left to do. A step that
    is not required (a bed) does not count."""
    count = sum(
        row["state"] == TODO and row["step"].required for row in checklist(thing.tournament, user)
    )
    label = (
        ngettext("%(count)s thing to do", "%(count)s things to do", count) % {"count": count}
        if count
        else gettext("Nothing to do")
    )
    return {"url": thing.url, "label": label, "tone": "warn" if count else "ok"}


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
