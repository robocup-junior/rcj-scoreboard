"""The Join links list and edit page, Ruling AT (auto-approve gives the referee role only when
ticked) and the standalone / slot manager setting."""

import re

import pytest
from django.urls import reverse

from core.models import JoinLink, Tournament
from core.models_people import Person, Role
from core.people import referee_role
from core.tests.factories import LeagueFactory, UserFactory, make_applicant
from core.views.join import link_role_labels
from soccer.models import Referee
from tests.helpers import give_permission, link_keys, roles

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _slot_manager(tournament):
    tournament.people_source = Tournament.PeopleSource.SLOT_MANAGER
    tournament.save(update_fields=["people_source"])


@pytest.fixture
def committee_client(client, tournament):
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    client.force_login(user)
    return client


class TestListAndEdit:
    def test_list_has_one_row_per_link_with_roles_status_and_qr(self, host_client, tournament):
        JoinLink.create_for(
            tournament, label="Inspectors", roles=roles(tournament, "soccer.inspector")
        )
        off = JoinLink.create_for(tournament, label="Old helpers", active=False)
        html = host_client.get(_url("join_links", tournament)).content.decode()
        assert "Add join link" in html
        assert _url("join_link_new", tournament) in html
        for link in tournament.join_links.all():
            assert _url("join_link_edit", tournament, pk=link.pk) in html
        assert "Soccer: Robot inspector" in html
        assert "join-qr-mini" in html
        # Each row has Edit and Delete buttons; the label itself is no link.
        assert html.count(">Edit</a>") == html.count(">Delete</button>") == 2
        # The old inline editor and its text links are gone.
        assert "Edit label, roles and approval" not in html
        assert off.label in html

    def test_edit_page_shows_the_qr_code_and_link_to_copy(self, host_client, tournament):
        link = JoinLink.create_for(tournament, label="Helpers")
        html = host_client.get(_url("join_link_edit", tournament, pk=link.pk)).content.decode()
        assert "join-link-large" in html and "join-qr-svg" in html
        assert link.code in html and "data-copy-target" in html
        for word in ("Back to Join links", "Save", "Cancel", "New code"):
            assert f">{word}</" in html, word
        # Turn off is the Active box; Delete is on the list.
        assert ">Turn off</" not in html and ">Delete</" not in html
        assert 'name="active"' in html and "info-tip" in html

    def test_create_opens_the_new_links_page(self, host_client, tournament):
        response = host_client.post(
            reverse("tournament:join_link_create", kwargs={"slug": tournament.slug}),
            {
                "action": "create",
                "then": "edit",
                "label": "Saturday",
                "roles_shown": "1",
                "roles": ["soccer.inspector"],
                "auto_approve": "on",
                "active_shown": "1",
                "active": "on",
            },
        )
        link = tournament.join_links.get(label="Saturday")
        assert response.url == _url("join_link_edit", tournament, pk=link.pk)
        assert link.auto_approve and link.active
        assert link_keys(link) == ["soccer.inspector"]

    def test_save_turns_a_link_off_and_new_code_replaces_the_code(self, host_client, tournament):
        link = JoinLink.create_for(tournament, label="Helpers")
        action = reverse(
            "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}
        )
        host_client.post(
            action,
            {"action": "save", "label": "Helpers", "active_shown": "1"},  # Active unticked
        )
        link.refresh_from_db()
        assert not link.active
        old = link.code
        host_client.post(action, {"action": "recreate"})
        link.refresh_from_db()
        assert link.active and link.code != old

    def test_preset_roles_are_a_grid_by_sport_without_committee_roles(
        self, host_client, tournament
    ):
        link = JoinLink.create_for(
            tournament, label="Helpers", roles=roles(tournament, "soccer.inspector")
        )
        url = _url("join_link_edit", tournament, pk=link.pk)
        html = host_client.get(url).content.decode()
        assert "link-role-grid" in html and 'scope="colgroup"' in html
        assert re.search(r'value="soccer.inspector"[^>]*checked', html)
        assert 'value="soccer.committee"' not in html and 'value="rescue.committee"' not in html
        action = reverse(
            "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}
        )
        host_client.post(
            action,
            {
                "action": "save",
                "label": "Helpers",
                "roles_shown": "1",
                "roles": ["soccer.committee", "soccer.inspector"],
            },
        )
        assert link_keys(link) == ["soccer.inspector"]

    def test_the_referee_tick_is_stored_on_the_link_and_an_unticked_save_removes_it(
        self, host_client, tournament
    ):
        link = JoinLink.create_for(tournament, label="Helpers")
        assert not link.gives_referee
        html = host_client.get(_url("join_link_edit", tournament, pk=link.pk)).content.decode()
        assert re.search(r'name="roles" value="referee"', html)
        assert not re.search(r'value="referee"[^>]*checked', html)
        action = reverse(
            "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}
        )
        form = {"action": "save", "label": "Helpers", "roles_shown": "1"}
        host_client.post(action, {**form, "roles": ["referee", "soccer.inspector"]})
        link = tournament.join_links.get(pk=link.pk)
        assert link.gives_referee
        assert referee_role(tournament) in link.roles.all()
        assert link_keys(link) == ["soccer.inspector", ""]
        html = host_client.get(_url("join_link_edit", tournament, pk=link.pk)).content.decode()
        assert re.search(r'value="referee"[^>]*checked', html)
        host_client.post(action, {**form, "roles": ["soccer.inspector"]})
        link = tournament.join_links.get(pk=link.pk)
        assert not link.gives_referee
        assert link_keys(link) == ["soccer.inspector"]

    def test_a_forged_referee_tick_is_ignored_when_the_poster_may_not_give_it(
        self, host_client, committee_client, tournament, monkeypatch
    ):
        link = JoinLink.create_for(tournament, label="Helpers")
        action = reverse(
            "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}
        )
        form = {"action": "save", "label": "Helpers", "roles_shown": "1", "roles": ["referee"]}
        # Someone who cannot edit links at all changes nothing.
        assert committee_client.post(action, form).status_code == 403
        assert not tournament.join_links.get(pk=link.pk).gives_referee
        # Someone who reaches the form but may not give the role: the tick is dropped.
        monkeypatch.setattr(
            "core.views.join.assignable_roles", lambda user, tournament: Role.objects.none()
        )
        host_client.post(action, form)
        assert not tournament.join_links.get(pk=link.pk).gives_referee

    def test_delete_removes_the_link_and_a_default_link_stays_gone(self, host_client, tournament):
        LeagueFactory(tournament=tournament, league_type="soccer")
        host_client.get(_url("join_links", tournament))
        default = tournament.join_links.get(label="Soccer volunteers")
        response = host_client.post(
            reverse(
                "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": default.pk}
            ),
            {"action": "delete"},
        )
        assert response.url == _url("join_links", tournament)
        host_client.get(_url("join_links", tournament))
        assert not tournament.join_links.exists()

    def test_a_committee_cannot_open_or_change_links(self, committee_client, tournament):
        link = JoinLink.create_for(tournament, label="Helpers")
        assert committee_client.get(_url("join_link_new", tournament)).status_code == 403
        assert (
            committee_client.get(_url("join_link_edit", tournament, pk=link.pk)).status_code == 403
        )
        action = reverse(
            "tournament:join_link_action", kwargs={"slug": tournament.slug, "pk": link.pk}
        )
        assert committee_client.post(action, {"action": "delete"}).status_code == 403
        assert tournament.join_links.filter(pk=link.pk).exists()


class TestAutoApproveReferee:
    """Ruling AT: an auto-approve link makes a referee only when Soccer: Referee is ticked."""

    @pytest.fixture
    def joiner(self, client):
        user = UserFactory(first_name="Grace", last_name="Hopper")
        client.force_login(user)
        return user

    def _join(self, client, link, **extra):
        return client.post(
            reverse("core:join_code", args=[link.code]),
            {"first_name": "Grace", "last_name": "Hopper", **extra},
        )

    def test_with_the_referee_role_ticked_they_are_a_referee_at_once(
        self, client, joiner, tournament
    ):
        league = LeagueFactory(tournament=tournament, league_type="soccer")
        link = JoinLink.create_for(tournament, auto_approve=True, roles=[referee_role(tournament)])
        self._join(client, link, leagues=[league.pk])
        person = tournament.people.get(user=joiner)
        assert person.status == Person.Status.APPROVED
        assert Referee.objects.filter(person=person, active=True).exists()
        assert person.assignments.filter(role__is_referee=True).exists()
        assert person.wishes_changed_at is None

    def test_without_it_they_are_approved_and_the_offer_waits(self, client, joiner, tournament):
        league = LeagueFactory(tournament=tournament, league_type="soccer")
        link = JoinLink.create_for(
            tournament, auto_approve=True, roles=roles(tournament, "soccer.inspector")
        )
        self._join(client, link, leagues=[league.pk])
        person = tournament.people.get(user=joiner)
        assert person.status == Person.Status.APPROVED
        assert not Referee.objects.filter(person=person, active=True).exists()
        assert not person.assignments.filter(role__is_referee=True).exists()
        assert person.assignments.filter(role__permission="soccer.inspector").exists()
        assert person.offers_to_referee
        # The "wishes changed" marker: the offer waits on the Approved tab.
        from core.applications import wishes_changed

        assert wishes_changed(person)

    def test_without_it_and_without_leagues_nothing_waits(self, client, joiner, tournament):
        LeagueFactory(tournament=tournament, league_type="soccer")
        link = JoinLink.create_for(
            tournament, auto_approve=True, roles=roles(tournament, "soccer.inspector")
        )
        assert self._join(client, link).status_code == 302  # the leagues are optional here
        person = tournament.people.get(user=joiner)
        assert person.status == Person.Status.APPROVED
        assert person.wishes_changed_at is None


class TestGeneralSection:
    def test_standalone_has_the_volunteer_form_switch_and_link(
        self, host_client, public_tournament
    ):
        html = host_client.get(_url("join_links", public_tournament)).content.decode()
        assert 'name="accept_volunteer_requests"' in html
        assert _url("volunteer_form", public_tournament) in html
        assert "data-slot-manager" not in html

    def test_the_general_switch_saves_only_itself(self, host_client, tournament):
        tournament.show_join_link_to_members = True
        tournament.save(update_fields=["show_join_link_to_members"])
        host_client.post(
            _url("join_link_settings", tournament), {"fields": "accept_volunteer_requests"}
        )
        tournament.refresh_from_db()
        assert not tournament.accept_volunteer_requests
        assert tournament.show_join_link_to_members

    def test_slot_manager_points_there_with_a_placeholder(self, host_client, tournament, settings):
        settings.SLOT_MANAGER_URL = ""
        _slot_manager(tournament)
        html = host_client.get(_url("join_links", tournament)).content.decode()
        assert "Volunteers apply in the" in html and "(link coming)" in html
        assert 'name="accept_volunteer_requests"' not in html
        settings.SLOT_MANAGER_URL = "https://slots.example.org/"
        html = host_client.get(_url("join_links", tournament)).content.decode()
        assert 'href="https://slots.example.org/"' in html


class TestPeopleSource:
    def test_slot_manager_hides_applications_and_answers_with_a_notice(
        self, host_client, tournament
    ):
        applications = _url("applications", tournament)
        dashboard = _url("dashboard", tournament)
        assert f'href="{applications}"' in host_client.get(dashboard).content.decode()
        _slot_manager(tournament)
        assert f'href="{applications}"' not in host_client.get(dashboard).content.decode()
        for name in ("applications", "applications_approved", "applications_declined"):
            response = host_client.get(_url(name, tournament))
            assert response.status_code == 200
            assert b"Volunteers apply in the" in response.content

    def test_the_volunteer_form_points_to_the_slot_manager(self, client, public_tournament):
        _slot_manager(public_tournament)
        client.force_login(UserFactory())
        response = client.get(_url("volunteer_form", public_tournament))
        assert response.status_code == 200
        assert b"Volunteers apply in the" in response.content
        assert b'name="first_name"' not in response.content
        assert not public_tournament.accepts_volunteer_requests

    def test_a_join_link_asks_only_the_name_and_adds_at_once(self, client, tournament):
        LeagueFactory(tournament=tournament, league_type="soccer")
        _slot_manager(tournament)
        link = JoinLink.create_for(tournament, roles=roles(tournament, "soccer.inspector"))
        user = UserFactory()
        client.force_login(user)
        html = client.get(reverse("core:join_code", args=[link.code])).content.decode()
        assert 'name="first_name"' in html and 'name="tshirt_size"' not in html
        assert 'name="leagues"' not in html
        client.post(
            reverse("core:join_code", args=[link.code]),
            {"first_name": "Ada", "last_name": "Lovelace"},
        )
        person = tournament.people.get(user=user)
        assert person.status == Person.Status.APPROVED
        assert person.assignments.filter(role__permission="soccer.inspector").exists()

    def test_the_setting_is_on_the_settings_form(self, host_client, tournament):
        html = host_client.get(_url("edit", tournament)).content.decode()
        assert 'name="people_source"' in html and 'name="slot_manager_season"' in html


class TestSlotManagerWaiting:
    """Ruling AV: applications sent before the switch to the slot manager stay decidable."""

    def test_waiting_applications_stay_decidable_until_none_waits(self, host_client, tournament):
        applicant = make_applicant(tournament=tournament, referee=False, last_name="Byron")
        _slot_manager(tournament)
        applications = _url("applications", tournament)
        dashboard = _url("dashboard", tournament)
        assert f'href="{applications}"' in host_client.get(dashboard).content.decode()
        page = host_client.get(applications)
        assert b"Volunteers apply in the" not in page.content and b"Byron" in page.content
        host_client.post(
            _url("application_decide", tournament, pk=applicant.pk), {"decision": "approve"}
        )
        applicant.refresh_from_db()
        assert applicant.status == Person.Status.APPROVED
        assert b"Volunteers apply in the" in host_client.get(applications).content
        aside = host_client.get(dashboard).content.decode()
        assert f'href="{applications}"' not in aside
        assert f'href="{_url("applications_settings", tournament)}"' in aside

    def test_a_waiting_applicant_who_opens_a_link_joins_at_once(self, client, tournament):
        user = UserFactory()
        make_applicant(tournament=tournament, user=user, referee=False)
        _slot_manager(tournament)
        link = JoinLink.create_for(tournament, roles=roles(tournament, "soccer.inspector"))
        client.force_login(user)
        url = reverse("core:join_code", args=[link.code])
        assert b'name="first_name"' in client.get(url).content
        client.post(url, {"first_name": "Ada", "last_name": "Lovelace"})
        person = tournament.people.get(user=user)
        assert person.status == Person.Status.APPROVED
        assert person.assignments.filter(role__permission="soccer.inspector").exists()

    def test_a_referee_link_walk_in_referees_every_soccer_league(self, client, tournament):
        soccer = LeagueFactory(tournament=tournament, league_type="soccer")
        _slot_manager(tournament)
        link = JoinLink.create_for(tournament, roles=[referee_role(tournament)])
        assert link.gives_referee
        user = UserFactory()
        client.force_login(user)
        client.post(
            reverse("core:join_code", args=[link.code]),
            {"first_name": "Ada", "last_name": "Lovelace"},
        )
        referee = Referee.objects.get(person__user=user)
        assert list(referee.league_eligibilities.values_list("league", flat=True)) == [soccer.pk]

    def test_a_link_names_no_committee_role_when_it_approves_at_once(self, tournament):
        _slot_manager(tournament)
        link = JoinLink.create_for(
            tournament, roles=roles(tournament, "soccer.committee", "soccer.inspector")
        )
        labels = link_role_labels(link)
        assert len(labels) == 1 and "ommittee" not in labels[0]


def test_past_tournaments_highlight_volunteer_applications_not_roles(host_client, tournament):
    html = host_client.get(_url("past_event_create", tournament)).content.decode()
    settings_url = _url("applications_settings", tournament)
    roles_url = _url("roles", tournament)
    assert re.search(rf'active"\s+href="{_url("applications", tournament)}"', html)
    assert not re.search(rf'active"\s+href="{roles_url}"', html)
    _slot_manager(tournament)
    html = host_client.get(_url("past_event_create", tournament)).content.decode()
    assert re.search(rf'active"\s+href="{settings_url}"', html)


def test_deleting_a_link_goes_back_to_next(host_client, tournament):
    link = JoinLink.create_for(tournament, roles=roles(tournament, "soccer.inspector"))
    back = _url("dashboard", tournament)
    response = host_client.post(
        _url("join_link_action", tournament, pk=link.pk), {"action": "delete", "next": back}
    )
    assert response.url == back
    assert not tournament.join_links.filter(pk=link.pk).exists()
