"""Personal tournament shortcuts use the existing preferences store."""

import pytest
from django.db import connection
from django.urls import reverse

from core.models import UserPreference
from core.tests.factories import TournamentFactory, TournamentMembershipFactory
from core.web.saved_filters import PINS
from tests.helpers import race_writes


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


def test_bad_shortcut_not_saved(host_client, tournament):
    for key, pinned in [("", True), ([], True), ("mail", "false")]:
        assert _pin(host_client, tournament, key, pinned).status_code == 400, (key, pinned)
    assert not UserPreference.objects.filter(key=PINS).exists()


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
@pytest.mark.parametrize("existing", [[], ["stage-9"]])
def test_two_tabs_keep_both_shortcuts(host_client, host, tournament, existing):
    """Keep the first insert or update open until the other tab waits on its lock."""
    if existing:
        UserPreference.objects.create(user=host, tournament=tournament, key=PINS, value=existing)
    race_writes(
        lambda: _pin(host_client, tournament, "mail"),
        lambda: _pin(host_client, tournament, "wizard"),
    )
    saved = host.preferences.get(tournament=tournament, key=PINS)
    assert saved.value == [*existing, "mail", "wizard"]
