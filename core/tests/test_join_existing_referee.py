"""Existing Soccer referees may join another discipline.

A referee is an approved person, so following a join link never makes them an applicant: an
auto-approve link gives its roles, any other link only adds the discipline (Ruling G)."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.people.models import Person
from core.tests.join_link_discipline_boundary_helpers import setup_link
from core.tests.volunteer_form_helpers import TICK
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.helpers import held_keys, link_keys

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


def _referee(tournament, user):
    return RefereeFactory(
        tournament=tournament,
        person__user=user,
        person__email=user.email,
        person__first_name="Ava",
        person__last_name="Helper",
    )


@pytest.mark.sweep
@pytest.mark.parametrize("auto", [True, False])
def test_existing_referee_can_join_rescue(client, auto):
    tournament, _, _host, link, user = setup_link(client, "rescue", auto)
    referee = _referee(tournament, user)
    url = reverse("core:join_code", args=[link.code])
    assert client.get(url).status_code == 200
    sent = client.post(url, {"first_name": "Ava", "last_name": "Helper", **TICK})
    assert sent.status_code == 302
    person = Person.objects.get(tournament=tournament, user=user)
    assert (person.pk, person.status) == (referee.person_id, "approved")
    assert "rescue" in person.discipline_list
    assert held_keys(tournament, user) == (set(link_keys(link)) if auto else set())
    assert list(Referee.objects.filter(tournament=tournament, person__user=user)) == [referee]
