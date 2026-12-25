"""Taking away the last referee role deletes the referee record: the person's page asks first,
the people grid refuses and points to the person's page (``core.people.referee_loss``)."""

import pytest
from django.urls import reverse

from core.people.models import Person, RoleAssignment
from core.people.role_tokens import assigned_tokens
from core.people.service import give_role, referee_role
from core.tests.factories import LeagueFactory
from core.tests.person_page_helpers import person_page_data, person_url
from core.tests.retract_helpers import signed_in, soccer_match
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

FETCH = {"X-Requested-With": "fetch"}


@pytest.fixture
def referee(tournament):
    referee = RefereeFactory(
        tournament=tournament,
        person__status=Person.Status.APPROVED,
        person__league_type="soccer",
    )
    RefereeLeagueEligibilityFactory(
        referee=referee, league=LeagueFactory(tournament=tournament, league_type="soccer")
    )
    give_role(referee.person, referee_role(tournament))
    return referee


@pytest.fixture
def host(tournament):
    return signed_in(make_caller("host", tournament))


def _without_referee(person) -> list[str]:
    return sorted(assigned_tokens([person])[person.pk] - {str(referee_role(person.tournament).pk)})


def test_the_last_referee_role_is_not_taken_without_the_person_page_asking(
    tournament, referee, host
):
    person = referee.person
    role = referee_role(tournament)
    # The people grid refuses and points to the person's page.
    data = {
        "row": [person.pk],
        f"row_type_{person.pk}": "soccer",
        f"row_roles_{person.pk}": [],
        f"shown_{person.pk}": [str(role.pk)],
    }
    response = host.post(
        reverse("tournament:people_inline_assign", kwargs={"slug": tournament.slug}),
        data,
        headers=FETCH,
    )
    assert not response.json()["ok"]
    assert f"{person.full_name}'s page" in response.json()["message"]
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert RoleAssignment.objects.filter(person=person, role=role).exists()

    # The person's page asks before the referee record goes (posted without opening it: the
    # stale-page tokens are not what these refusals are about).
    page = person_page_data(person, assigned_roles=_without_referee(person), confirm_referee=None)
    url = person_url(tournament, person)
    response = host.post(url, page)
    assert response.status_code == 400
    error = " ".join(response.context["form"].errors["confirm_referee"])
    assert "deletes" in error and "1 referee league" in error and "calendar feed link" in error
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert RoleAssignment.objects.filter(person=person, role__is_referee=True).exists()

    # A referee with a match gets the refusal, not the confirm.
    seat = soccer_match(tournament, referee)
    response = host.post(url, page)
    assert response.status_code == 400
    errors = response.context["form"].errors
    assert "confirm_referee" not in errors
    assert "1 match(es), played or still to play" in " ".join(errors["assigned_roles"])
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert seat.__class__.objects.filter(pk=seat.pk).exists()
    refused = host.post(url, {**page, "confirm_referee": "on"})  # nor does the confirm help
    assert refused.status_code == 400
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert RoleAssignment.objects.filter(person=person, role=role).exists()
    seat.delete()

    response = host.post(url, {**page, "confirm_referee": "on"})
    assert response.status_code == 302
    assert not Referee.objects.filter(pk=referee.pk).exists()
    assert person.__class__.objects.filter(pk=person.pk).exists()
    assert not RoleAssignment.objects.filter(person=person).exists()
