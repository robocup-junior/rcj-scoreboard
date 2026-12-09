"""Taking away the last referee role deletes the referee record: the person's page asks first,
the people grid refuses and points to the person's page (``core.people.referee_loss``)."""

import pytest
from django.urls import reverse

from core.people.models import Person, RoleAssignment
from core.people.service import assigned_tokens, give_role, referee_role
from core.tests.factories import LeagueFactory
from core.tests.person_page_helpers import post_person_page
from core.tests.retract_helpers import signed_in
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


def test_the_person_page_asks_before_the_referee_record_goes(tournament, referee, host):
    person = referee.person
    response = post_person_page(
        host,
        tournament,
        person,
        assigned_roles=_without_referee(person),
        confirm_referee=None,
    )

    assert response.status_code == 400
    error = " ".join(response.context["form"].errors["confirm_referee"])
    assert "deletes" in error and "1 referee league" in error and "calendar feed link" in error
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert RoleAssignment.objects.filter(person=person, role__is_referee=True).exists()

    response = post_person_page(
        host,
        tournament,
        person,
        assigned_roles=_without_referee(person),
        confirm_referee="on",
    )
    assert response.status_code == 302
    assert not Referee.objects.filter(pk=referee.pk).exists()


def test_the_grid_refuses_to_take_the_last_referee_role(tournament, referee, host):
    person = referee.person
    role = referee_role(tournament)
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


def test_a_referee_with_a_match_gets_the_refusal_not_the_confirm(tournament, referee, host):
    from core.tests.retract_helpers import soccer_match

    seat = soccer_match(tournament, referee)
    person = referee.person
    response = post_person_page(
        host,
        tournament,
        person,
        assigned_roles=_without_referee(person),
        confirm_referee=None,
    )

    assert response.status_code == 400
    errors = response.context["form"].errors
    assert "confirm_referee" not in errors
    assert "1 match(es), played or still to play" in " ".join(errors["assigned_roles"])
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert seat.__class__.objects.filter(pk=seat.pk).exists()
