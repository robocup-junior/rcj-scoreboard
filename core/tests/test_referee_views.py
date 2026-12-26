import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, UserFactory
from core.tests.person_page_helpers import person_page_data, person_url
from soccer.models import RefereeLeagueEligibility
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

BACK = "/back/to/autoplace/"
BACK_ENCODED = "next=%2Fback%2Fto%2Fautoplace%2F"


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _local(tour, day, hour, minute=0):
    return datetime.datetime.combine(
        day, datetime.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )


@pytest.fixture
def tour(public_tournament):
    return public_tournament


@pytest.fixture
def referee(tour):
    return RefereeFactory(tournament=tour, person__first_name="Ada", person__last_name="Lovelace")


@pytest.fixture
def window(referee):
    return PersonAvailabilityFactory(referee=referee)


@pytest.fixture
def assigned_league(tour, referee):
    """Assign ``referee`` to a match in league IR (the factory wires eligibility + window)."""
    league = LeagueFactory(tournament=tour, abbrev="IR")
    match = MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=_local(tour, tour.start_date, 9),
        duration=datetime.timedelta(minutes=25),
    )
    MatchRefereeFactory(match=match, referee=referee)
    return league


def test_the_person_page_saves_a_referee_and_refuses_to_strand_an_assigned_one(
    host_client, tour, referee, assigned_league
):
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    # The saves are posted without opening the page: the stale-page tokens are not their subject.
    response = host_client.post(
        person_url(tour, referee.person),
        person_page_data(
            referee.person,
            {"leagues": [assigned_league.pk], "wanted_leagues": []},
            first_name="New",
            last_name="Name",
            next=BACK,
        ),
    )
    assert response.status_code == 302
    assert response.url == BACK
    referee.person.refresh_from_db()
    assert referee.person.first_name == "New"
    leagues = referee.league_eligibilities.values_list("league_id", flat=True)
    assert list(leagues) == [assigned_league.pk], "the eligibility follows the card"

    # One page, posted twice: a refused post changes nothing the page shows.
    page = person_page_data(referee.person, {"leagues": [], "wanted_leagues": []})
    inactive = {k: v for k, v in page.items() if k != "referee-active"}
    for data, expected in (
        (page, b"assigned to matches"),
        ({**inactive, "referee-leagues": [assigned_league.pk]}, b"Cannot deactivate"),
    ):
        response = host_client.post(person_url(tour, referee.person), data)
        assert response.status_code == 400, expected
        assert expected in response.content
        referee.refresh_from_db()
        assert referee.active is True
        assert RefereeLeagueEligibility.objects.filter(
            referee=referee, league=assigned_league
        ).exists()


@pytest.fixture
def rated(tour):
    return RefereeFactory(
        tournament=tour,
        person__first_name="Rae",
        person__last_name="Rated",
        experience_level="2.5",
        past_events=7,
    )


def test_the_referee_pages_for_everyone_else(client, client_for, tour, referee, window, rated):
    referee.person.notes = "SECRET-internal-note"
    referee.person.save()
    RefereeLeagueEligibilityFactory(
        referee=referee, league=LeagueFactory(tournament=tour, abbrev="IR")
    )
    RefereeFactory(tournament=tour, experience_level="4.0", person__last_name="Zzz")
    RefereeFactory(tournament=tour, experience_level=None, person__last_name="Aaa")
    # Not a public page (core.mixins.PUBLIC_PAGES): a linked referee is the lowest caller.
    other = client_for("referee")
    response = other.get(_url("referee_detail", tour, pk=referee.pk))
    assert response.status_code == 200
    page = response.content.decode()
    assert b"<code>IR</code>" in response.content and "Lovelace" in page
    assert b"SECRET-internal-note" not in response.content
    assert "Show in the People view" not in page, "availability is for managers"
    assert 'name="first_name"' not in page and "Delete" not in page
    assert _url("referee_matches", tour, pk=referee.pk) in page
    # Experience is staff only, and the order does not reveal it.
    listing = other.get(_url("referee_list", tour)).content
    assert b"Rated" in listing and b"Lovelace" in listing and b">Windows<" not in listing
    assert b"Experience" not in listing and b"2.5" not in listing
    assert listing.index(b"Aaa") < listing.index(b"Zzz")
    detail = other.get(_url("referee_detail", tour, pk=rated.pk)).content
    assert b"Rated" in detail
    assert b"data-referee-card" not in detail and b"2.5" not in detail
    assert b'value="7"' not in detail

    # Availability follows the referee-manage capability, and a referee sees their own.
    for role, sees in (("soccer.committee", True), ("soccer.inspector", False)):
        user = UserFactory()
        give_permission(user, tour, role)
        client.force_login(user)
        page = client.get(_url("referee_detail", tour, pk=referee.pk), follow=True).content
        assert (b"Show in the People view" in page) is sees, role
    referee.person.user = UserFactory()
    referee.person.save(update_fields=["user"])
    client.force_login(referee.person.user)
    own = client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    assert "Show in the People view" in own
