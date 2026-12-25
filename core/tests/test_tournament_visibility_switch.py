"""W-29: the public/private switch and the public link on the dashboard."""

import pytest

from tests.helpers import url

pytestmark = pytest.mark.django_db


def test_host_makes_the_tournament_public_and_back(client_for, tournament):
    assert client_for("host").post(url("visibility", tournament)).status_code == 302
    tournament.refresh_from_db()
    assert not tournament.is_public  # a post without a choice changes nothing
    host = client_for("host")
    html = host.get(url("dashboard", tournament)).content.decode()
    assert "Make public" in html and "data-public-link" in html
    assert host.post(url("visibility", tournament), {"public": "1"}).status_code == 302
    tournament.refresh_from_db()
    assert tournament.is_public
    assert "Make private" in host.get(url("dashboard", tournament)).content.decode()
    host.post(url("visibility", tournament), {"public": "0"})
    tournament.refresh_from_db()
    assert not tournament.is_public
