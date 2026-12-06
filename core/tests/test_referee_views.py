import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from core.tests.person_page_helpers import person_url, post_person_page
from soccer.models import Referee, RefereeLeagueEligibility
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from tests.helpers import give_permission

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
    return PersonAvailabilityFactory(referee=referee)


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


def test_the_person_page_renames_syncs_eligibility_and_goes_back_to_next(host_client, tour):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    referee = RefereeFactory(tournament=tour, person__first_name="Old")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    response = post_person_page(
        host_client,
        tour,
        referee.person,
        {"leagues": [ir.pk], "wanted_leagues": []},
        first_name="New",
        last_name="Name",
        next=BACK,
    )
    assert response.status_code == 302
    assert response.url == BACK
    referee.person.refresh_from_db()
    assert referee.person.first_name == "New"
    assert list(referee.league_eligibilities.values_list("league_id", flat=True)) == [ir.pk]


@pytest.mark.parametrize("change", ["drop_league", "deactivate"])
def test_edit_refuses_to_strand_an_assigned_referee(
    host_client, tour, referee, assigned_league, change
):
    card = {"leagues": [], "wanted_leagues": []}
    if change == "deactivate":
        card = {"leagues": [assigned_league.pk], "active": None}
    response = post_person_page(host_client, tour, referee.person, card)
    assert response.status_code == 400
    referee.refresh_from_db()
    assert referee.active is True
    assert RefereeLeagueEligibility.objects.filter(referee=referee, league=assigned_league).exists()
    expected = b"assigned to matches" if change == "drop_league" else b"Cannot deactivate"
    assert expected in response.content


def test_detail_for_host_shows_notes_and_points_hours_to_the_referee_calendar(
    host_client, tour, window
):
    referee = window.person.referee
    referee.person.notes = "SECRET-internal-note"
    referee.person.save()
    response = host_client.get(_url("referee_detail", tour, pk=referee.pk), follow=True)
    assert b"SECRET-internal-note" in response.content
    assert b"Show in the People view" in response.content
    assert f"?by=people&amp;referee={referee.pk}".encode() in response.content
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


def test_the_person_page_carries_next(host_client, tour, referee):
    response = host_client.get(person_url(tour, referee.person), {"next": BACK})
    assert response.context["next_url"] == BACK


def test_list_links_carry_next(host_client, tour, referee):
    response = host_client.get(_url("referee_list", tour), {"next": BACK})
    assert response.context["next_url"] == BACK
    page = person_url(tour, referee.person)
    assert f"{page}?next={BACK}#referee".encode() in response.content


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
    detail = client.get(_url("referee_detail", tour, pk=rated.pk), follow=True)
    assert b"Rated" in listing.content and b"Rated" in detail.content
    assert (b"Experience" in listing.content) is sees
    assert (b"2.5" in listing.content) is sees
    assert (b"Referee experience:" in detail.content) is sees
    assert (b"2.5" in detail.content) is sees
    assert (b"7 past tournaments" in detail.content) is sees


def test_list_order_does_not_reveal_experience_to_non_managers(client_for, tour):
    RefereeFactory(tournament=tour, experience_level="4.0", person__last_name="Zzz")
    RefereeFactory(tournament=tour, experience_level=None, person__last_name="Aaa")
    html = client_for("referee").get(_url("referee_list", tour)).content
    assert html.index(b"Aaa") < html.index(b"Zzz")


def test_the_person_page_cancels_back_to_where_it_was_opened_from(host_client, tour, referee):
    response = host_client.get(person_url(tour, referee.person), {"next": BACK})
    assert f'href="{BACK}"'.encode() in response.content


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
    detail = client.get(_url("referee_detail", tour, pk=referee.pk), follow=True).content.decode()
    listing = client.get(_url("referee_list", tour)).content.decode()
    assert ("Show in the People view" in detail) is sees
    # RF-01 removes the Windows column for everyone; detail access remains role-scoped.
    assert ">Windows<" not in listing
    assert "Lovelace" in detail and "Lovelace" in listing


@pytest.mark.parametrize("role, sees", [("soccer.committee", True), ("soccer.inspector", False)])
def test_availability_follows_the_referee_manage_cap(client, tour, referee, window, role, sees):
    from core.tests.factories import UserFactory

    user = UserFactory()
    give_permission(user, tour, role)
    client.force_login(user)
    detail = client.get(_url("referee_detail", tour, pk=referee.pk), follow=True).content.decode()
    listing = client.get(_url("referee_list", tour)).content.decode()
    assert ("Show in the People view" in detail) is sees
    # RF-01 removes the Windows column for everyone; detail access remains role-scoped.
    assert ">Windows<" not in listing


def test_referee_sees_own_availability(client, tour, referee, window):
    from core.tests.factories import UserFactory

    referee.person.user = UserFactory()
    referee.person.save(update_fields=["user"])
    client.force_login(referee.person.user)
    assert (
        "Show in the People view"
        in client.get(_url("referee_detail", tour, pk=referee.pk)).content.decode()
    )


def test_there_is_no_new_referee_page(host_client, tournament):
    """Staff add a referee by giving a person the Referee role; the old create page is gone."""
    assert host_client.get(f"/t/{tournament.slug}/referees/new/").status_code == 404
    assert "New referee" not in host_client.get(_url("referee_list", tournament)).content.decode()


@pytest.mark.parametrize("name", ["referee_edit", "referee_detail"])
def test_the_old_referee_urls_forward_to_the_person_page_and_keep_next(
    host_client, tour, referee, name
):
    response = host_client.get(_url(name, tour, pk=referee.pk), {"next": BACK})
    assert response.status_code == 302
    assert response.url == f"{person_url(tour, referee.person)}?{BACK_ENCODED}#referee"


def test_the_person_page_holds_every_link_the_old_referee_page_had(host_client, tour, window):
    referee = window.person.referee
    page = host_client.get(_url("referee_detail", tour, pk=referee.pk), follow=True).content
    page = page.decode()
    assert 'name="first_name"' in page  # the person's own form is the page
    assert "data-referee-card" in page  # with the Referee card in it
    assert _url("referee_delete", tour, pk=referee.pk) in page
    assert _url("referee_matches", tour, pk=referee.pk) in page
    assert "Show in the People view" in page
    assert 'id="conflicts"' in page


def test_the_old_referee_urls_save_nothing(host_client, tour, referee):
    data = {"first_name": "Renamed", "last_name": "Person", "active": "on"}
    assert host_client.post(_url("referee_detail", tour, pk=referee.pk), data).status_code == 403
    assert host_client.post(_url("referee_edit", tour, pk=referee.pk), data).status_code == 405
    referee.person.refresh_from_db()
    assert referee.person.first_name == "Ada"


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
    """The referee role has no permission set: the card's Active switch never grants (or takes
    away) results entry; a referee edits only their assigned matches (can_edit_match)."""
    from core.roles import Cap
    from core.scopes import can
    from core.tests.factories import UserFactory

    user = UserFactory()
    referee = RefereeFactory(tournament=tour, person__user=user, person__email=user.email)
    person = referee.person
    post_person_page(host_client, tour, person, {"active": "on"})
    assert not can(user, tour, Cap.RESULTS_ENTER, sport="soccer")
    post_person_page(host_client, tour, person, {"active": None})
    referee.refresh_from_db()
    assert not referee.active
    assert not can(user, tour, Cap.RESULTS_ENTER, sport="soccer")
    post_person_page(host_client, tour, person, {"active": "on"})
    assert not can(user, tour, Cap.RESULTS_ENTER, sport="soccer")
