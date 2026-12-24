"""Posting a person's page (``core.views.person_page.PersonUpdateView``) as its form does: the person's
own fields and, for a referee, the Referee card under the ``referee`` prefix. Both start from what
is stored, so a test names only what it changes."""

import datetime
import re
import types
import zoneinfo

import pytest
from django.urls import reverse

from core.forms.availability import availability_initial
from core.people.availability import day_picks, save_days
from core.people.models import Person
from core.people.role_tokens import assigned_tokens
from core.people.spoken import split_languages
from core.tests.factories import LeagueFactory, StageFactory, UserFactory
from soccer.models import Referee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)


@pytest.fixture
def assigned(public_tournament):
    """An approved referee with a person (and account), the whole of day 0 and day 1, and a match
    at 10:00 on day 0 that they are assigned to."""
    tournament = public_tournament
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user = UserFactory()
    referee = RefereeFactory(
        tournament=tournament, person__user=user, person__status=Person.Status.APPROVED
    )
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    person = referee.person
    day_0 = tournament.start_date
    save_days(person, {day_0: None, day_0 + datetime.timedelta(days=1): None})
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    match = MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=datetime.datetime.combine(day_0, datetime.time(10), tzinfo=tz),
        duration=datetime.timedelta(minutes=25),
    )
    MatchRefereeFactory(match=match, referee=referee)
    return types.SimpleNamespace(
        tournament=tournament, user=user, person=person, referee=referee, match=match
    )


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
        "external_id": person.external_id or "",
        "gender": person.gender,
        "age": "" if person.age is None else person.age,
        "country": person.country.code if person.country else "",
        "region": person.region,
        "english_proficiency": person.english_proficiency,
        "tshirt_size": person.tshirt_size,
        "languages": split_languages(person.languages),
        "notes": person.notes,
        "preferences": person.preferences,
        "past_tournaments": [
            f"{past['role']}|{past['year']}|{past['name']}" for past in person.past_tournaments
        ],
        "disciplines": person.discipline_list,
        "assigned_roles": sorted(assigned_tokens([person])[person.pk]),
        "confirm_availability": "keep",  # a day left out goes; its matches stay assigned
        "confirm_referee": "on",  # the last referee role may go, as the box allows
        **availability_initial(day_picks(person)),
    }
    if person.user_id:
        data["link_account"] = "on"
    data.update(fields)
    referee = Referee.objects.filter(person=person).first()
    if referee is not None:
        merged = {**card_data(referee), **(card or {})}
        data.update({f"referee-{name}": value for name, value in merged.items()})
    return {name: value for name, value in data.items() if value is not None}


def shown_inputs(response) -> dict:
    """The ``shown_*`` inputs of a rendered person page, as its save posts them."""
    shown: dict = {}
    for name, value in re.findall(
        r'<input type="hidden" name="(shown_\w+|(?:referee-)?token)" value="([^"]*)"',
        response.content.decode(),
    ):
        if name == "shown_roles":
            shown.setdefault(name, []).append(value)
        else:
            shown[name] = value
    return shown


def opened_page(client, tournament, person, card=None, **fields) -> dict:
    """:func:`person_page_data` with the ``shown_*`` inputs the page renders now, as a page
    opened at this moment posts them."""
    shown = shown_inputs(client.get(person_url(tournament, person)))
    return {**shown, **person_page_data(person, card, **fields)}


def post_person_page(client, tournament, person, card=None, **fields):
    """Post the person's page, as opened just before. ``fields`` may carry ``next``."""
    data = opened_page(client, tournament, person, card, **fields)
    return client.post(person_url(tournament, person), data)
