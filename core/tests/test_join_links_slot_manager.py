"""A tournament whose people come from the slot manager serves no join links (Ruling BA).

The switch is per tournament and only read where links are served: nothing about a link is
changed when it flips, so switching back to "Entered here" makes the links work as before."""

import pytest
from django.urls import reverse

from core.models import JoinLink, Tournament
from core.people.join_links import ensure_default_join_links
from core.people.service import referee_role
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from tests.helpers import roles

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _source(tournament, source):
    tournament.people_source = source
    tournament.save(update_fields=["people_source"])


def _slot_manager(tournament):
    _source(tournament, Tournament.PeopleSource.SLOT_MANAGER)


def _standalone(tournament):
    _source(tournament, Tournament.PeopleSource.STANDALONE)


def _join(code):
    return reverse("core:join_code", args=[code])


def _state(link):
    link.refresh_from_db()
    return (
        link.label,
        link.code,
        link.active,
        link.revoked_at,
        link.auto_approve,
        sorted(link.roles.values_list("pk", flat=True)),
    )


@pytest.fixture
def link(tournament):
    return JoinLink.create_for(
        tournament, label="Inspectors", roles=roles(tournament, "soccer.inspector")
    )


class TestNoDefaultLinks:
    def test_standalone_makes_one_per_league_slot_manager_makes_none(self, tournament):
        LeagueFactory(tournament=tournament, league_type="soccer")
        _slot_manager(tournament)
        assert ensure_default_join_links(tournament) == []
        assert not tournament.join_links.exists()
        _standalone(tournament)
        [made] = ensure_default_join_links(tournament)
        assert made.seed_discipline == "soccer"

    def test_opening_the_join_links_page_makes_none_in_slot_manager_mode(
        self, host_client, tournament
    ):
        LeagueFactory(tournament=tournament, league_type="soccer")
        _slot_manager(tournament)
        assert host_client.get(_url("join_links", tournament)).status_code == 200
        assert not tournament.join_links.exists()


class TestJoinLinksPage:
    def test_it_shows_only_the_slot_manager_notice_with_a_placeholder(
        self, host_client, tournament, link, settings
    ):
        settings.SLOT_MANAGER_URL = ""
        _slot_manager(tournament)
        html = host_client.get(_url("join_links", tournament)).content.decode()
        assert "slot manager" in html and "(link coming)" in html
        assert "no join links here" in html
        assert "data-join-link-list" not in html and "Add join link" not in html
        assert link.label not in html and "Delete" not in html
        settings.SLOT_MANAGER_URL = "https://slots.example.org/"
        html = host_client.get(_url("join_links", tournament)).content.decode()
        assert 'href="https://slots.example.org/"' in html

    def test_standalone_still_lists_the_links(self, host_client, tournament, link):
        html = host_client.get(_url("join_links", tournament)).content.decode()
        assert "data-join-link-list" in html and link.label in html and "Add join link" in html

    def test_the_new_and_edit_pages_answer_with_the_notice(self, host_client, tournament, link):
        _slot_manager(tournament)
        for page in (
            _url("join_link_new", tournament),
            _url("join_link_edit", tournament, pk=link.pk),
        ):
            response = host_client.get(page)
            assert response.status_code == 200, page
            html = response.content.decode()
            assert "no join links here" in html and "data-join-link-form" not in html, page

    @pytest.mark.parametrize("action", ["save", "delete"])
    def test_a_forged_post_changes_nothing(self, host_client, tournament, link, action):
        _slot_manager(tournament)
        before = _state(link)
        response = host_client.post(
            _url("join_link_action", tournament, pk=link.pk),
            {"action": action, "label": "Hijacked", "auto_approve": "on", "roles_shown": "1"},
        )
        assert response.status_code == 200
        assert _state(link) == before
        assert tournament.join_links.count() == 1

    def test_a_forged_create_makes_no_link(self, host_client, tournament):
        _slot_manager(tournament)
        response = host_client.post(
            _url("join_link_create", tournament), {"action": "create", "label": "Sneaky"}
        )
        assert response.status_code == 200
        assert not tournament.join_links.exists()

    def test_standalone_a_post_still_works(self, host_client, tournament, link):
        host_client.post(
            _url("join_link_action", tournament, pk=link.pk),
            {"action": "save", "label": "Renamed", "roles_shown": "1"},
        )
        link.refresh_from_db()
        assert link.label == "Renamed"

    def test_access_is_checked_before_the_notice(self, client, tournament, link):
        _slot_manager(tournament)
        client.force_login(UserFactory())
        # A private tournament is a 404 to someone not linked to it.
        assert client.get(_url("join_links", tournament)).status_code == 404
        response = client.post(
            _url("join_link_action", tournament, pk=link.pk), {"action": "delete"}
        )
        assert response.status_code == 404
        assert tournament.join_links.filter(pk=link.pk).exists()


class TestJoinCodes:
    def test_a_code_answers_a_notice_and_creates_no_person(
        self, client, tournament, link, settings
    ):
        settings.SLOT_MANAGER_URL = ""
        _slot_manager(tournament)
        user = UserFactory()
        client.force_login(user)
        response = client.get(_join(link.code))
        assert response.status_code == 200
        html = response.content.decode()
        assert "slot manager" in html and "(link coming)" in html
        assert 'name="first_name"' not in html
        sent = client.post(
            _join(link.code), {"first_name": "Ada", "last_name": "Lovelace", "privacy_notice": "on"}
        )
        assert sent.status_code == 200
        assert not tournament.people.filter(user=user).exists()

    def test_the_code_entry_page_leads_to_the_notice(self, client, tournament, link):
        _slot_manager(tournament)
        client.force_login(UserFactory())
        response = client.get(reverse("core:join"), {"code": link.code}, follow=True)
        assert response.redirect_chain[-1][0] == _join(link.code)
        assert 'name="first_name"' not in response.content.decode()
        assert b"slot manager" in response.content

    def test_even_a_switched_off_link_answers_the_notice(self, client, tournament, link):
        link.active = False
        link.save(update_fields=["active"])
        _slot_manager(tournament)
        client.force_login(UserFactory())
        response = client.get(_join(link.code))
        assert response.status_code == 200 and b"slot manager" in response.content

    def test_auto_approve_links_add_nobody(self, client, tournament):
        auto = JoinLink.create_for(
            tournament,
            label="Referees",
            auto_approve=True,
            roles=[referee_role(tournament), *roles(tournament, "soccer.inspector")],
        )
        _slot_manager(tournament)
        user = UserFactory()
        client.force_login(user)
        client.post(
            _join(auto.code), {"first_name": "Ada", "last_name": "Lovelace", "privacy_notice": "on"}
        )
        assert not tournament.people.filter(user=user).exists()

    def test_a_signed_out_caller_is_sent_to_sign_in_first(self, client, tournament, link):
        _slot_manager(tournament)
        response = client.get(_join(link.code))
        assert response.status_code == 302 and "/accounts/login/" in response["Location"]

    def test_only_the_slot_manager_tournament_is_inert(self, client, tournament, link):
        other = TournamentFactory(is_public=True)
        working = JoinLink.create_for(other, label="Open", roles=roles(other, "soccer.inspector"))
        _slot_manager(tournament)
        user = UserFactory()
        client.force_login(user)
        assert b"slot manager" in client.get(_join(link.code)).content
        page = client.get(_join(working.code))
        assert page.status_code == 200 and b'name="first_name"' in page.content
        client.post(
            _join(working.code),
            {"first_name": "Ada", "last_name": "Lovelace", "privacy_notice": "on"},
        )
        assert other.people.filter(user=user).exists()
        assert not tournament.people.filter(user=user).exists()


class TestSwitchingBack:
    def test_the_switch_never_touches_a_link_and_standalone_works_again(self, client, tournament):
        on = JoinLink.create_for(
            tournament, label="On", roles=roles(tournament, "soccer.inspector")
        )
        off = JoinLink.create_for(tournament, label="Off", active=False)
        before = (_state(on), _state(off))
        user = UserFactory()
        client.force_login(user)

        _slot_manager(tournament)
        assert b"slot manager" in client.get(_join(on.code)).content
        _standalone(tournament)

        assert (_state(on), _state(off)) == before
        assert on.active and not off.active
        page = client.get(_join(on.code))
        assert page.status_code == 200 and b'name="first_name"' in page.content
        assert client.get(_join(off.code)).status_code == 404  # still off
        client.post(
            _join(on.code), {"first_name": "Ada", "last_name": "Lovelace", "privacy_notice": "on"}
        )
        assert tournament.people.filter(user=user).exists()


class TestSidebarAndMembers:
    def _labels(self, client, tournament):
        response = client.get(_url("dashboard", tournament))
        return [item["label"] for item in response.context["nav_people"]]

    def test_the_sidebar_has_no_join_links_item_in_slot_manager_mode(self, host_client, tournament):
        assert "Join links" in self._labels(host_client, tournament)
        _slot_manager(tournament)
        labels = self._labels(host_client, tournament)
        assert "Join links" not in labels and "Everyone" in labels

    def test_members_are_shown_no_link_on_the_tournament_page(self, host_client, tournament, link):
        assert host_client.get(_url("dashboard", tournament)).context["join_links"]
        _slot_manager(tournament)
        assert host_client.get(_url("dashboard", tournament)).context["join_links"] == []

    def test_the_referees_page_does_not_point_to_join_links(self, host_client, tournament):
        assert (
            _url("join_links", tournament)
            in host_client.get(_url("referee_list", tournament)).content.decode()
        )
        _slot_manager(tournament)
        html = host_client.get(_url("referee_list", tournament)).content.decode()
        assert _url("join_links", tournament) not in html
