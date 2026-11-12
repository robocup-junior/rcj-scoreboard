"""A committee may edit its roles without changing a volunteer's primary discipline."""

import pytest
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, StaffGrantFactory, UserFactory, VolunteerFactory

pytestmark = pytest.mark.django_db

ROLE = {"soccer": "soccer.scorekeeper", "rescue": "rescue.judge"}


def committee(client, tournament, sport):
    user = UserFactory()
    StaffGrantFactory(tournament=tournament, user=user, role=f"{sport}.committee")
    client.force_login(user)


def save(client, tournament, sport, volunteer, target):
    return client.post(
        reverse("tournament:volunteer_inline_assign", kwargs={"slug": tournament.slug})
        + f"?sport={sport}",
        {
            "row": [volunteer.pk],
            f"row_type_{volunteer.pk}": target,
            f"row_roles_{volunteer.pk}": [ROLE[sport], f"{sport}.committee"],
            f"shown_{volunteer.pk}": list(
                StaffGrant.objects.filter(
                    tournament=tournament, user_id=volunteer.user_id
                ).values_list("role", flat=True)
            ),
        },
        headers={"x-requested-with": "fetch"},
    )


@pytest.mark.parametrize("primary,secondary", [("soccer", "rescue"), ("rescue", "soccer")])
@pytest.mark.parametrize("layout", ["table", "grid"])
def test_secondary_committee_can_save_roles_from_the_rendered_page(
    client, tournament, primary, secondary, layout
):
    for sport in (primary, secondary):
        LeagueFactory(tournament=tournament, league_type=sport)
    volunteer = VolunteerFactory(
        tournament=tournament,
        league_type=primary,
        disciplines=f"{primary},{secondary}",
        staff_roles=[ROLE[primary]],
    )
    committee(client, tournament, secondary)
    response = client.get(
        reverse(f"{secondary}:volunteers", kwargs={"slug": tournament.slug}), {"view": layout}
    )
    assert response.status_code == 200
    assert volunteer in response.context["volunteers"]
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
    assert set(
        StaffGrant.objects.filter(tournament=tournament, user=volunteer.user).values_list(
            "role", flat=True
        )
    ) == {ROLE[primary], ROLE[secondary]}


@pytest.mark.parametrize("target", ["rescue", "onstage", ""])
def test_secondary_committee_cannot_change_even_to_its_own_primary_type(client, tournament, target):
    volunteer = VolunteerFactory(
        tournament=tournament, league_type="soccer", disciplines="soccer,rescue"
    )
    committee(client, tournament, "rescue")
    response = save(client, tournament, "rescue", volunteer, target)
    assert response.status_code == 400
    assert "Only organizers can move" in response.json()["message"]
    volunteer.refresh_from_db()
    assert volunteer.discipline_list == ["soccer", "rescue"]
    assert not StaffGrant.objects.filter(tournament=tournament, user=volunteer.user).exists()


def test_primary_committee_can_still_save_its_roles(client, tournament):
    volunteer = VolunteerFactory(tournament=tournament, league_type="rescue")
    committee(client, tournament, "rescue")
    response = save(client, tournament, "rescue", volunteer, "rescue")
    assert response.status_code == 200 and response.json()["ok"]
    volunteer.refresh_from_db()
    assert volunteer.discipline_list == ["rescue"]
    assert set(volunteer.user.staff_grants.values_list("role", flat=True)) == {ROLE["rescue"]}
