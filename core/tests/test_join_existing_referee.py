"""Existing Soccer referees may join another discipline.

A referee is an approved person, so following a join link never makes them an applicant: an
auto-approve link gives its roles, any other link only adds the discipline (Ruling G)."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.people.models import Person
from core.tests.join_link_discipline_boundary_helpers import setup_link
from soccer.tests.factories import RefereeFactory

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


def test_existing_referee_still_redirects_from_soccer_link(client):
    tournament, _, _, link, user = setup_link(client, "soccer", True)
    referee = _referee(tournament, user)
    response = client.get(reverse("core:join_code", args=[link.code]))
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:my_matches", kwargs={"slug": tournament.slug}
    )
    assert list(Person.objects.filter(tournament=tournament, user=user)) == [referee.person]
