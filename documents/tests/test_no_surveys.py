import pytest
from django.urls import NoReverseMatch, reverse

from core.tests.factories import TournamentFactory, add_staff


def test_survey_routes_are_gone():
    with pytest.raises(NoReverseMatch):
        reverse("surveys:list", kwargs={"slug": "cup"})
    with pytest.raises(NoReverseMatch):
        reverse("portal:survey", kwargs={"slug": "cup", "team_pk": 1, "survey_pk": 1})


@pytest.mark.django_db
def test_sidebar_has_no_surveys(client):
    tournament = TournamentFactory()
    client.force_login(add_staff(tournament, "host"))

    html = client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()

    assert "Surveys" not in html
