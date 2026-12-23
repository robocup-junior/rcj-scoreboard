"""A committee may edit its roles without changing a volunteer's primary discipline."""

import pytest
from django.urls import reverse

from core.tests.facet_runner import rolled_back, run_facets
from core.tests.factories import LeagueFactory, PersonFactory, UserFactory
from tests.helpers import give_permission, held_keys

pytestmark = pytest.mark.django_db

ROLE = {"soccer": "soccer.inspector", "rescue": "rescue.judge"}


def committee(client, tournament, sport):
    user = UserFactory()
    give_permission(user, tournament, f"{sport}.committee")
    client.force_login(user)


def save(client, tournament, sport, volunteer, target):
    return client.post(
        reverse("tournament:people_inline_assign", kwargs={"slug": tournament.slug})
        + f"?sport={sport}",
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": target,
            # A forged committee role is refused outright: test_people_views covers it.
            f"row_roles_{volunteer.pk}": [ROLE[sport]],
            f"shown_{volunteer.pk}": list(held_keys(tournament, volunteer.user)),
        },
        headers={"x-requested-with": "fetch"},
    )


def facet_secondary_committee_can_save_roles_from_the_rendered_page(client, tournament):
    for primary, secondary, layout in [("soccer", "rescue", "table"), ("rescue", "soccer", "grid")]:
        with rolled_back(
            (
                primary,
                secondary,
                layout,
            )
        ):
            for sport in (primary, secondary):
                LeagueFactory(tournament=tournament, league_type=sport)
            volunteer = PersonFactory(
                tournament=tournament,
                league_type=primary,
                disciplines=f"{primary},{secondary}",
                staff_roles=[ROLE[primary]],
            )
            committee(client, tournament, secondary)
            response = client.get(
                reverse(f"{secondary}:people", kwargs={"slug": tournament.slug}), {"view": layout}
            )
            assert response.status_code == 200
            assert volunteer in response.context["people"]
            assert (
                f'<input type="hidden" name="row_type_{volunteer.pk}" value="{primary}">'.encode()
                in response.content
            )

            response = save(client, tournament, secondary, volunteer, primary)

            assert response.status_code == 200
            assert response.json()["ok"]
            volunteer.refresh_from_db()
            assert volunteer.league_type == primary
            assert volunteer.discipline_list == [primary, secondary]
            assert held_keys(tournament, volunteer.user) == {ROLE[primary], ROLE[secondary]}


def facet_secondary_committee_cannot_change_even_to_its_own_primary_type(client, tournament):
    for target in ["rescue", ""]:
        with rolled_back((target,)):
            volunteer = PersonFactory(
                tournament=tournament, league_type="soccer", disciplines="soccer,rescue"
            )
            committee(client, tournament, "rescue")
            response = save(client, tournament, "rescue", volunteer, target)
            assert response.status_code == 400
            assert "Only organizers can move" in response.json()["message"]
            volunteer.refresh_from_db()
            assert volunteer.discipline_list == ["soccer", "rescue"]
            assert not held_keys(tournament, volunteer.user)


def facet_primary_committee_can_still_save_its_roles(client, tournament):
    volunteer = PersonFactory(tournament=tournament, league_type="rescue")
    committee(client, tournament, "rescue")
    response = save(client, tournament, "rescue", volunteer, "rescue")
    assert response.status_code == 200 and response.json()["ok"]
    volunteer.refresh_from_db()
    assert volunteer.discipline_list == ["rescue"]
    assert held_keys(tournament, volunteer.user) == {ROLE["rescue"]}


def test_a_secondary_committee_saves_roles_but_moves_no_volunteer(client, tournament):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_secondary_committee_can_save_roles_from_the_rendered_page,
        facet_secondary_committee_cannot_change_even_to_its_own_primary_type,
        facet_primary_committee_can_still_save_its_roles,
    )
