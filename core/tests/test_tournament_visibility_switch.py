"""W-29: the public/private switch and the public link on the dashboard, and the wording a
visitor gets for a private tournament."""

import pytest
from django.urls import reverse

from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _dash(t):
    return reverse("tournament:dashboard", kwargs={"slug": t.slug})


def _switch(t):
    return reverse("tournament:visibility", kwargs={"slug": t.slug})


def test_host_makes_the_tournament_public_and_back(client_for, tournament):
    host = client_for("host")
    html = host.get(_dash(tournament)).content.decode()
    assert "Make public" in html and "data-public-link" in html
    assert host.post(_switch(tournament), {"public": "1"}).status_code == 302
    tournament.refresh_from_db()
    assert tournament.is_public
    assert "Make private" in host.get(_dash(tournament)).content.decode()
    host.post(_switch(tournament), {"public": "0"})
    tournament.refresh_from_db()
    assert not tournament.is_public


def test_switch_is_host_only(client_for, tournament):
    assert_access(
        client_for, _switch(tournament), method="post", anon=404, viewer=403, scorer=403, host=302
    )


def test_a_private_tournament_tells_visitors_it_is_private(client_for, tournament):
    response = client_for("anon").get(_dash(tournament))
    assert response.status_code == 404
    assert "This tournament is private" in response.content.decode()
