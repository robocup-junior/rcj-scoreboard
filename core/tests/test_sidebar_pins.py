"""Personal tournament shortcuts use the existing preferences store."""

import pytest
from django.urls import reverse

from core.models import UserPreference
from core.tests.factories import TournamentFactory, TournamentMembershipFactory
from core.web.saved_filters import PINS


def _pin(client, tournament, key, pinned=True):
    return client.post(
        reverse("tournament:sidebar_pin", args=[tournament.slug]),
        data={"key": key, "pinned": pinned},
        content_type="application/json",
    )


def test_order_and_removal_are_personal_to_one_tournament(host_client, host, tournament):
    other = TournamentFactory()
    TournamentMembershipFactory(tournament=other, user=host)
    someone = TournamentMembershipFactory(tournament=tournament).user
    UserPreference.objects.create(user=someone, tournament=tournament, key=PINS, value=["wizard"])
    _pin(host_client, other, "mail")
    _pin(host_client, tournament, "stage-9")
    _pin(host_client, tournament, "league-1")
    assert _pin(host_client, tournament, "stage-9").json()["pins"] == ["stage-9", "league-1"]
    assert _pin(host_client, tournament, "stage-9", False).json()["pins"] == ["league-1"]
    _pin(host_client, tournament, "league-1", False)
    assert list(host.preferences.filter(key=PINS).values_list("value", flat=True)) == [["mail"]]
    assert someone.preferences.get(key=PINS).value == ["wizard"]


@pytest.mark.parametrize("key, pinned", [("", True), ([], True), ("mail", "false")])
def test_bad_shortcut_not_saved(host_client, tournament, key, pinned):
    assert _pin(host_client, tournament, key, pinned).status_code == 400
    assert not UserPreference.objects.filter(key=PINS).exists()
