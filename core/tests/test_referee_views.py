import datetime
import zoneinfo

import pytest
from django.urls import reverse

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
from tests.helpers import assert_access, give_permission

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
    return RefereeFactory(tournament=tour, person__first_name="Ada", person__last_name="Lovelace")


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


@pytest.mark.parametrize(
    "name, kind",
    [
        ("referee_create", None),
        ("referee_edit", "referee"),
        ("referee_delete", "referee"),
    ],
)
def test_mutation_views_are_host_only(client_for, tour, referee, window, name, kind):
    kwargs = {"referee": {"pk": referee.pk}, "window": {"pk": referee.pk, "aid": window.pk}}
    url = _url(name, tour, **kwargs.get(kind, {}))
    # The edit URL only forwards to the referee's one page (DET-1).
    assert_access(
        client_for, url, anon="login", referee=403, host=302 if name == "referee_edit" else 200
    )
    assert_access(client_for, url, method="post", data=_window_data(tour), referee=403)
    assert RefereeAvailability.objects.filter(pk=window.pk).exists()
    if name in ("referee_edit", "referee_delete"):
        assert b"Lovelace" in client_for("host").get(url, follow=True).content


@pytest.mark.parametrize("next_value", [BACK, "https://evil.com"])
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
    referee = Referee.objects.get(tournament=tour, person__last_name="Lovelace")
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
    referee = RefereeFactory(tournament=tour, person__first_name="Old")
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
    referee.person.refresh_from_db()
    assert referee.person.first_name == "New"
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
    assert response.status_code == 400
    referee.refresh_from_db()
    assert referee.active is True
    assert RefereeLeagueEligibility.objects.filter(referee=referee, league=assigned_league).exists()
    expected = b"assigned to matches" if change == "drop_league" else b"Cannot deactivate"
    assert expected in response.content


def test_detail_for_host_shows_notes_and_points_hours_to_the_referee_calendar(
    host_client, tour, window
):
    referee = window.referee
    referee.person.notes = "SECRET-internal-note"
    referee.person.save()
    response = host_client.get(_url("referee_detail", tour, pk=referee.pk))
    assert b"SECRET-internal-note" in response.content
    assert b"Show on the referee calendar" in response.content
    assert f"?referee={referee.pk}".encode() in response.content
    assert b"Add a window" not in response.content and b"availability/new" not in response.content
    assert b'value="None"' not in response.content
    # Below the top bar, whose match-code jump always carries its own ``next``.
    assert b'name="next"' not in response.content.split(b"</header>", 1)[1]


def test_detail_for_a_linked_low_role_hides_notes_and_shows_eligibility(client_for, tour, referee):
    RefereeLeagueEligibilityFactory(
        referee=referee, league=LeagueFactory(tournament=tour, abbrev="IR")
    )
    referee.person.notes = "SECRET-internal-note"
    referee.person.save()
    # Not a public page (core.mixins.PUBLIC_PAGES): a linked referee is the lowest caller.
    response = client_for("referee").get(_url("referee_detail", tour, pk=referee.pk))
    assert response.status_code == 200
    assert b"<code>IR</code>" in response.content
    assert b"SECRET-internal-note" not in response.content


def test_detail_carries_next_on_inline_form(host_client, tour, referee):
    response = host_client.get(_url("referee_detail", tour, pk=referee.pk), {"next": BACK})
    assert response.context["next_url"] == BACK


def test_list_links_carry_next(host_client, tour, referee):
    response = host_client.get(_url("referee_list", tour), {"next": BACK})
    assert response.context["next_url"] == BACK
    detail = _url("referee_detail", tour, pk=referee.pk)
    assert f"{detail}?next={BACK}".encode() in response.content


def test_list_orders_most_experienced_first_and_unrated_last(host_client, tour):
    RefereeFactory(tournament=tour, experience_level=None, person__last_name="Zzz")
    RefereeFactory(tournament=tour, experience_level="2.5", person__last_name="Aaa")
    html = host_client.get(_url("referee_list", tour)).content
    assert html.index(b"Aaa") < html.index(b"Zzz")


@pytest.fixture
def rated(tour):
    return RefereeFactory(
        tournament=tour,
        person__first_name="Rae",
        person__last_name="Rated",
        experience_level="2.5",
        past_events=7,
    )


# The referee pages are for linked people only (core.mixins.PUBLIC_PAGES): a referee is the low role.
@pytest.mark.parametrize("who, sees", [("referee", False), ("host", True)])
def test_experience_is_staff_only_on_list_and_detail(client_for, tour, rated, who, sees):
    client = client_for(who)
    listing = client.get(_url("referee_list", tour))
    detail = client.get(_url("referee_detail", tour, pk=rated.pk))
    assert b"Rated" in listing.content and b"Rated" in detail.content
    assert (b"Experience" in listing.content) is sees
    assert (b"2.5" in listing.content) is sees
    assert (b"Experience:" in detail.content) is sees
    assert (b"2.5" in detail.content) is sees
    assert (b"7 past tournaments" in detail.content) is sees


def test_list_order_does_not_reveal_experience_to_non_managers(client_for, tour):
    RefereeFactory(tournament=tour, experience_level="4.0", person__last_name="Zzz")
    RefereeFactory(tournament=tour, experience_level=None, person__last_name="Aaa")
    html = client_for("referee").get(_url("referee_list", tour)).content
    assert html.index(b"Aaa") < html.index(b"Zzz")


def test_form_cancel_link_carries_next(host_client, tour):
    response = host_client.get(_url("referee_create", tour), {"next": BACK})
    assert append_next(_url("referee_list", tour), BACK).encode() in response.content


@pytest.mark.parametrize("name", ["referee_detail", "referee_edit"])
def test_cross_tournament_referee_404s(host_client, tour, name):
    foreign = RefereeFactory(tournament=TournamentFactory(is_public=True))
    assert host_client.get(_url(name, tour, pk=foreign.pk)).status_code == 404


@pytest.mark.parametrize("name", ["referee_delete"])
def test_http_delete_is_rejected(host_client, tour, referee, name):
    assert host_client.delete(_url(name, tour, pk=referee.pk)).status_code == 405


def test_delete_refused_while_assigned_to_a_match(host_client, tour, referee, assigned_league):
    response = host_client.post(_url("referee_delete", tour, pk=referee.pk))
    assert response.status_code == 200
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert b"cannot be deleted" in response.content.lower()


@pytest.mark.parametrize("role, sees", [("referee", False), ("host", True)])
def test_availability_is_hidden_from_the_public(client_for, tour, referee, window, role, sees):
    client = client_for(role)
    detail = client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    listing = client.get(_url("referee_list", tour)).content.decode()
    assert ("Show on the referee calendar" in detail) is sees
    # RF-01 removes the Windows column for everyone; detail access remains role-scoped.
    assert ">Windows<" not in listing
    assert "Lovelace" in detail and "Lovelace" in listing


@pytest.mark.parametrize("role, sees", [("soccer.committee", True), ("soccer.inspector", False)])
def test_availability_follows_the_referee_manage_cap(client, tour, referee, window, role, sees):
    from core.tests.factories import UserFactory

    user = UserFactory()
    give_permission(user, tour, role)
    client.force_login(user)
    detail = client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    listing = client.get(_url("referee_list", tour)).content.decode()
    assert ("Show on the referee calendar" in detail) is sees
    # RF-01 removes the Windows column for everyone; detail access remains role-scoped.
    assert ">Windows<" not in listing


def test_referee_sees_own_availability(client, tour, referee, window):
    from core.tests.factories import UserFactory

    referee.person.user = UserFactory()
    referee.person.save(update_fields=["user"])
    client.force_login(referee.person.user)
    assert (
        "Show on the referee calendar"
        in client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    )


def test_referee_create_needs_no_time_and_stores_none(host_client, tournament):
    response = host_client.post(
        _url("referee_create", tournament),
        {"first_name": "New", "last_name": "Referee", "active": "on"},
    )
    assert response.status_code == 302
    assert not tournament.referees.get(person__first_name="New").availability.exists()


def test_the_edit_url_forwards_to_the_one_page_and_keeps_next(host_client, tour, referee):
    response = host_client.get(_url("referee_edit", tour, pk=referee.pk), {"next": BACK})
    assert response.status_code == 302
    assert response.url == f"{_url('referee_detail', tour, pk=referee.pk)}?{BACK_ENCODED}"


def test_the_one_page_holds_every_link_the_old_detail_page_had(host_client, tour, window):
    referee = window.referee
    page = host_client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    assert 'name="first_name"' in page  # the edit form is the page
    assert _url("referee_delete", tour, pk=referee.pk) in page
    assert _url("referee_matches", tour, pk=referee.pk) in page
    assert "Show on the referee calendar" in page
    assert 'id="conflicts"' in page


def test_the_one_page_saves_on_post(host_client, tour, referee):
    response = host_client.post(
        _url("referee_detail", tour, pk=referee.pk),
        {"first_name": "Renamed", "last_name": "Person", "active": "on"},
    )
    assert response.status_code == 302
    referee.person.refresh_from_db()
    assert referee.person.first_name == "Renamed"


@pytest.mark.parametrize("who", ["referee"])
def test_without_the_capability_the_page_is_read_only(client_for, tour, referee, who):
    client = client_for(who)
    page = client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    assert "Lovelace" in page
    assert 'name="first_name"' not in page and "Delete" not in page
    assert _url("referee_matches", tour, pk=referee.pk) in page
    response = client.post(
        _url("referee_detail", tour, pk=referee.pk),
        {"first_name": "X", "last_name": "Y", "active": "on"},
    )
    assert response.status_code in (302, 403, 404)  # never a save
    referee.refresh_from_db()
    referee.person.refresh_from_db()
    assert referee.person.first_name != "X"


def test_the_referee_role_gives_no_results_entry_whatever_active_says(host_client, tour):
    """The referee role has no permission set: the form's Active switch never grants (or takes
    away) results entry; a referee edits only their assigned matches (can_edit_match)."""
    from core.roles import Cap
    from core.scopes import can
    from core.tests.factories import UserFactory

    user = UserFactory()
    referee = RefereeFactory(tournament=tour, person__user=user)
    data = {"first_name": "Ada", "last_name": "Lovelace", "email": user.email}
    url = _url("referee_detail", tour, pk=referee.pk)
    host_client.post(url, {**data, "active": "on"})
    assert not can(user, tour, Cap.RESULTS_ENTER, sport="soccer")
    host_client.post(url, data)
    referee.refresh_from_db()
    assert not referee.active
    assert not can(user, tour, Cap.RESULTS_ENTER, sport="soccer")
    host_client.post(url, {**data, "active": "on"})
    assert not can(user, tour, Cap.RESULTS_ENTER, sport="soccer")
