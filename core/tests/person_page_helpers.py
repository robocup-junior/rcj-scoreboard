"""Posting a person's page (``core.views.person_page.PersonUpdateView``) as its form does: the person's
own fields and, for a referee, the Referee card under the ``referee`` prefix. Both start from what
is stored, so a test names only what it changes."""

from django.urls import reverse

from core.people.service import assigned_tokens
from soccer.models import Referee


def person_url(tournament, person):
    return reverse("tournament:person_edit", kwargs={"slug": tournament.slug, "pk": person.pk})


def card_data(referee) -> dict:
    """The Referee card as it stands, as a post (``referee-`` fields)."""
    wants = referee.league_eligibilities.filter(wants=True).values_list("league_id", flat=True)
    data = {
        "leagues": list(referee.league_eligibilities.values_list("league_id", flat=True)),
        "wanted_leagues": list(wants),
        "conflict_teams": list(referee.conflicts.values_list("team_id", flat=True)),
        "organizations": "; ".join(referee.organizations or []),
        "home_region": (referee.regions or [""])[0],
        "other_regions": list((referee.regions or [])[1:]),
        "experience_level": "" if referee.experience_level is None else referee.experience_level,
        "past_events": "" if referee.past_events is None else referee.past_events,
    }
    if referee.active:
        data["active"] = "on"
    return data


def person_page_data(person, card=None, **fields) -> dict:
    """The person's page as stored (a referee's card too), with ``fields`` replacing the person's
    and ``card`` the card's (a value of ``None`` leaves the field out of the post)."""
    data = {
        "first_name": person.first_name,
        "last_name": person.last_name,
        "email": person.email or (person.user.email if person.user_id else ""),
        "assigned_roles": sorted(assigned_tokens([person])[person.pk]),
        "confirm_availability": "on",  # the post sends no days: the hours go, as the box allows
    }
    if person.user_id:
        data["link_account"] = "on"
    data.update(fields)
    referee = Referee.objects.filter(person=person).first()
    if referee is not None:
        merged = {**card_data(referee), **(card or {})}
        data.update({f"referee-{name}": value for name, value in merged.items()})
    return {name: value for name, value in data.items() if value is not None}


def post_person_page(client, tournament, person, card=None, **fields):
    """Post the person's page. ``fields`` may carry ``next``."""
    return client.post(person_url(tournament, person), person_page_data(person, card, **fields))
