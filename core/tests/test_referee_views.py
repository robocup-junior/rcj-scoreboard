import datetime
import zoneinfo

import pytest
from django.test import Client
from django.urls import reverse

from core.models import TournamentMembership
from core.nav import append_next
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from soccer.models import Referee, RefereeAvailability, RefereeLeagueEligibility
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

BACK = "/back/to/autoplace/"
BACK_ENCODED = "next=%2Fback%2Fto%2Fautoplace%2F"


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _window_data(tour, **overrides):
    return {
        "date": tour.start_date.isoformat(),
        "starts_at": "09:00",
        "ends_at": "12:00",
        **overrides,
    }


def _local(tour, day, hour, minute=0):
    return datetime.datetime.combine(
        day, datetime.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )


@pytest.fixture
def tour(public_tournament):
    return public_tournament


@pytest.fixture
def referee(tour):
    return RefereeFactory(tournament=tour, first_name="Ada", last_name="Lovelace")


@pytest.fixture
def window(referee):
    return RefereeAvailabilityFactory(referee=referee)


@pytest.fixture
def assigned_league(tour, referee):
    """Assign ``referee`` to a match in league IR (the factory wires eligibility + window)."""
    league = LeagueFactory(tournament=tour, abbrev="IR")
    match = MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=_local(tour, tour.start_date, 9),
        duration=datetime.timedelta(minutes=25),
    )
    MatchRefereeFactory(match=match, referee=referee)
    return league


@pytest.mark.parametrize("name", ["referee_list", "referee_detail"])
def test_read_views_follow_tournament_visibility(client, tournament, name):
    referee = RefereeFactory(tournament=tournament, last_name="Lovelace")
    url = _url(name, tournament, **({"pk": referee.pk} if name == "referee_detail" else {}))
    assert client.get(url).status_code == 404
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    response = client.get(url)
    assert response.status_code == 200
    assert b"Lovelace" in response.content


@pytest.mark.parametrize(
    "name, kind",
    [
        ("referee_create", None),
        ("referee_edit", "referee"),
        ("referee_delete", "referee"),
        ("referee_availability_create", "referee"),
        ("referee_availability_edit", "window"),
        ("referee_availability_delete", "window"),
    ],
)
def test_mutation_views_are_host_only(client_for, tour, referee, window, name, kind):
    kwargs = {"referee": {"pk": referee.pk}, "window": {"pk": referee.pk, "aid": window.pk}}
    url = _url(name, tour, **kwargs.get(kind, {}))
    assert_access(client_for, url, anon="login", editor=403, host=200)
    assert_access(client_for, url, method="post", data=_window_data(tour), editor=403)
    assert RefereeAvailability.objects.filter(pk=window.pk).exists()
    if name in ("referee_edit", "referee_delete"):
        assert b"Lovelace" in client_for("host").get(url).content


@pytest.mark.parametrize("next_value", [None, BACK, "https://evil.com"])
def test_create_saves_referee_with_eligibility(host_client, tour, next_value):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    data = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "active": True,
        "leagues": [ir.pk, vis.pk],
    }
    if next_value:
        data["next"] = next_value
    response = host_client.post(_url("referee_create", tour), data)
    referee = Referee.objects.get(tournament=tour, last_name="Lovelace")
    assert set(referee.league_eligibilities.values_list("league_id", flat=True)) == {ir.pk, vis.pk}
    detail = _url("referee_detail", tour, pk=referee.pk)
    assert response.status_code == 302
    if next_value == BACK:  # an intermediate step: carry the safe ``next`` on
        assert response.url.startswith(detail)
        assert BACK_ENCODED in response.url
    else:
        assert response.url == detail


def test_edit_renames_syncs_eligibility_and_carries_next(host_client, tour):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    referee = RefereeFactory(tournament=tour, first_name="Old")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    response = host_client.post(
        _url("referee_edit", tour, pk=referee.pk),
        {
            "first_name": "New",
            "last_name": "Name",
            "active": True,
            "leagues": [ir.pk],
            "next": BACK,
        },
    )
    assert response.status_code == 302
    assert response.url.startswith(_url("referee_detail", tour, pk=referee.pk))
    assert BACK_ENCODED in response.url
    referee.refresh_from_db()
    assert referee.first_name == "New"
    assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [ir.pk]


@pytest.mark.parametrize("change", ["drop_league", "deactivate"])
def test_edit_refuses_to_strand_an_assigned_referee(
    host_client, tour, referee, assigned_league, change
):
    data = {"first_name": "Ada", "last_name": "Lovelace", "active": "on", "leagues": []}
    if change == "deactivate":
        data.update(leagues=[assigned_league.pk])
        del data["active"]
    response = host_client.post(_url("referee_edit", tour, pk=referee.pk), data)
    assert response.status_code == 200
    referee.refresh_from_db()
    assert referee.active is True
    assert RefereeLeagueEligibility.objects.filter(referee=referee, league=assigned_league).exists()
    expected = b"assigned to matches" if change == "drop_league" else b"Cannot deactivate"
    assert expected in response.content


def test_detail_for_host_shows_windows_notes_and_inline_form(host_client, tour, window):
    referee = window.referee
    referee.notes = "SECRET-internal-note"
    referee.save()
    response = host_client.get(_url("referee_detail", tour, pk=referee.pk))
    assert b"09:00" in response.content
    assert b"SECRET-internal-note" in response.content
    assert _url("referee_availability_create", tour, pk=referee.pk).encode() in response.content
    assert response.context["availability_form"] is not None
    assert b'value="None"' not in response.content
    # Below the top bar, whose match-code jump always carries its own ``next``.
    assert b'name="next"' not in response.content.split(b"</header>", 1)[1]


def test_detail_for_anon_hides_notes_and_shows_eligibility(client, tour, referee):
    RefereeLeagueEligibilityFactory(
        referee=referee, league=LeagueFactory(tournament=tour, abbrev="IR")
    )
    referee.notes = "SECRET-internal-note"
    referee.save()
    response = client.get(_url("referee_detail", tour, pk=referee.pk))
    assert response.status_code == 200
    assert b"<code>IR</code>" in response.content
    assert b"SECRET-internal-note" not in response.content


def test_detail_carries_next_on_inline_form(host_client, tour, referee):
    response = host_client.get(_url("referee_detail", tour, pk=referee.pk), {"next": BACK})
    assert response.context["next_url"] == BACK
    assert f'name="next" value="{BACK}"'.encode() in response.content


def test_list_links_carry_next(host_client, tour, referee):
    response = host_client.get(_url("referee_list", tour), {"next": BACK})
    assert response.context["next_url"] == BACK
    detail = _url("referee_detail", tour, pk=referee.pk)
    assert f"{detail}?next={BACK}".encode() in response.content


def test_list_orders_positionless_referee_last(host_client, tour):
    RefereeFactory(tournament=tour, position=None, last_name="Zzz")
    RefereeFactory(tournament=tour, position=1, last_name="Aaa")
    html = host_client.get(_url("referee_list", tour)).content
    assert html.index(b"Aaa") < html.index(b"Zzz")


def test_form_cancel_link_carries_next(host_client, tour):
    response = host_client.get(_url("referee_create", tour), {"next": BACK})
    assert append_next(_url("referee_list", tour), BACK).encode() in response.content


@pytest.mark.parametrize("next_value", [None, BACK, "//evil.com/phish"])
def test_availability_create_stores_aware_window(host_client, tour, referee, next_value):
    data = _window_data(tour, **({"next": next_value} if next_value else {}))
    response = host_client.post(_url("referee_availability_create", tour, pk=referee.pk), data)
    assert response.status_code == 302
    # The terminal step consumes a safe ``next``; anything else lands on the detail.
    detail = _url("referee_detail", tour, pk=referee.pk)
    assert response.url == (BACK if next_value == BACK else detail)
    assert referee.availability.get().starts_at == _local(tour, tour.start_date, 9)


def test_availability_create_outside_range_rerenders(host_client, tour, referee):
    outside = (tour.end_date + datetime.timedelta(days=5)).isoformat()
    response = host_client.post(
        _url("referee_availability_create", tour, pk=referee.pk), _window_data(tour, date=outside)
    )
    assert response.status_code == 200
    assert referee.availability.count() == 0
    errors = response.context["form"].errors.values()
    assert any("date range" in " ".join(errs) for errs in errors)


def test_availability_edit_and_delete(host_client, tour, referee, window):
    kwargs = {"pk": referee.pk, "aid": window.pk}
    response = host_client.post(
        _url("referee_availability_edit", tour, **kwargs),
        _window_data(tour, starts_at="10:00", ends_at="11:30"),
    )
    assert response.status_code == 302
    window.refresh_from_db()
    assert window.starts_at == _local(tour, tour.start_date, 10)
    assert window.ends_at == _local(tour, tour.start_date, 11, 30)
    response = host_client.post(_url("referee_availability_delete", tour, **kwargs))
    assert response.status_code == 302
    assert not RefereeAvailability.objects.filter(pk=window.pk).exists()


@pytest.mark.parametrize("name", ["referee_detail", "referee_edit"])
def test_cross_tournament_referee_404s(host_client, tour, name):
    foreign = RefereeFactory(tournament=TournamentFactory(is_public=True))
    assert host_client.get(_url(name, tour, pk=foreign.pk)).status_code == 404


@pytest.mark.parametrize(
    "name, method",
    [("referee_availability_edit", "get"), ("referee_availability_delete", "post")],
)
def test_cross_referee_window_404s(host_client, tour, referee, name, method):
    other_window = RefereeAvailabilityFactory(referee=RefereeFactory(tournament=tour))
    url = _url(name, tour, pk=referee.pk, aid=other_window.pk)
    assert getattr(host_client, method)(url).status_code == 404
    assert RefereeAvailability.objects.filter(pk=other_window.pk).exists()


@pytest.mark.parametrize("name", ["referee_delete", "referee_availability_delete"])
def test_http_delete_is_rejected(host_client, tour, referee, window, name):
    kwargs = {"pk": referee.pk, **({"aid": window.pk} if "availability" in name else {})}
    assert host_client.delete(_url(name, tour, **kwargs)).status_code == 405


def test_delete_refused_while_assigned_to_a_match(host_client, tour, referee, assigned_league):
    response = host_client.post(_url("referee_delete", tour, pk=referee.pk))
    assert response.status_code == 200
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert b"cannot be deleted" in response.content.lower()


@pytest.mark.parametrize(
    "role, sees", [("anon", False), ("viewer", False), ("editor", True), ("host", True)]
)
def test_availability_is_hidden_from_the_public(client_for, tour, referee, window, role, sees):
    client = client_for(role)
    detail = client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    listing = client.get(_url("referee_list", tour)).content.decode()
    assert ("09:00" in detail) is sees
    assert (">Availability<" in detail) is sees
    assert (">Windows<" in listing) is sees
    assert "Lovelace" in detail and "Lovelace" in listing


def test_referee_sees_own_availability(client, tour, referee, window):
    from core.tests.factories import UserFactory

    referee.user = UserFactory()
    referee.save(update_fields=["user"])
    client.force_login(referee.user)
    assert "09:00" in client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()


class TestRefereeMembership:
    """Linking an account grants the view-only REFEREE role, and it outlives the link."""

    @pytest.fixture
    def private_tour(self, tournament):
        return tournament

    def _link(self, client, tour, referee=None, email="ref@example.test", **extra):
        data = {"first_name": "Ada", "last_name": "Lovelace", "active": True, "email": email}
        data.update(extra)
        name, kwargs = ("referee_edit", {"pk": referee.pk}) if referee else ("referee_create", {})
        return client.post(_url(name, tour, **kwargs), data)

    def test_linking_grants_the_referee_role_and_private_access(self, client_for, private_tour):
        assert self._link(client_for("host"), private_tour).status_code == 302
        membership = TournamentMembership.objects.get(
            tournament=private_tour, user__email="ref@example.test"
        )
        assert membership.role == TournamentMembership.Role.REFEREE
        ref_client = Client()
        ref_client.force_login(membership.user)
        assert ref_client.get(_url("my_matches", private_tour)).status_code == 200
        assert ref_client.get(_url("dashboard", private_tour)).status_code == 200

    def test_unlinked_referee_gets_no_membership(self, client_for, private_tour):
        self._link(client_for("host"), private_tour, email="")
        assert not TournamentMembership.objects.filter(
            role=TournamentMembership.Role.REFEREE
        ).exists()

    def test_linking_keeps_an_existing_role(self, client_for, private_tour, editor):
        self._link(client_for("host"), private_tour, email=editor.email)
        membership = TournamentMembership.objects.get(tournament=private_tour, user=editor)
        assert membership.role == TournamentMembership.Role.EDITOR

    @pytest.mark.parametrize("how", ["unlink", "deactivate", "delete"])
    def test_membership_survives_unlink_deactivate_and_delete(self, client_for, private_tour, how):
        host = client_for("host")
        self._link(host, private_tour)
        referee = Referee.objects.get(tournament=private_tour)
        if how == "unlink":
            self._link(host, private_tour, referee=referee, email="")
        elif how == "deactivate":
            self._link(host, private_tour, referee=referee, active="")
        else:
            host.post(_url("referee_delete", private_tour, pk=referee.pk))
        remaining = Referee.objects.filter(pk=referee.pk)
        expected = {"unlink": [(None, True)], "deactivate": [(referee.user_id, False)]}
        assert list(remaining.values_list("user_id", "active")) == expected.get(how, [])
        assert TournamentMembership.objects.filter(
            tournament=private_tour,
            user__email="ref@example.test",
            role=TournamentMembership.Role.REFEREE,
        ).exists()
