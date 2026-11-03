"""Host-added checklist items (#379): checks and notices, scoping, audit."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from soccer.inspection_custom import checklist_for
from soccer.models import (
    Inspection,
    InspectionCustomItem,
    InspectionMeasurement,
    LeagueInspectionProfile,
)
from soccer.tests.factories import InspectionCustomItemFactory, LeagueInspectionProfileFactory
from tests.audit_guard import unlogged_writes


@pytest.fixture
def inspector_client(client, tournament):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
    client.force_login(user)
    return client


@pytest.fixture
def profile(league):
    return LeagueInspectionProfileFactory(league=league, category="entry_sk", robots_per_team=1)


def url(name, league, **extra):
    return reverse(name, kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, **extra})


@pytest.mark.django_db
class TestScoping:
    def test_league_and_tournament_items_apply_to_the_right_checklists(self, league, profile):
        other = LeagueFactory(tournament=league.tournament, abbrev="OT")
        mine = InspectionCustomItemFactory(tournament=league.tournament, league=league)
        everywhere = InspectionCustomItemFactory(tournament=league.tournament)
        elsewhere = InspectionCustomItemFactory(tournament=league.tournament, league=other)
        other_category = InspectionCustomItemFactory(
            tournament=league.tournament, category="vision"
        )
        off = InspectionCustomItemFactory(tournament=league.tournament, active=False)
        criteria, _ = checklist_for(league, "entry_sk")
        keys = {c.key for c in criteria}
        assert {mine.key, everywhere.key} <= keys
        assert not {elsewhere.key, other_category.key, off.key} & keys

    def test_notices_are_not_criteria(self, league):
        notice = InspectionCustomItemFactory(
            tournament=league.tournament, league=league, kind="notice"
        )
        criteria, notices = checklist_for(league, "entry_sk")
        assert notices == [notice]
        assert notice.key not in {c.key for c in criteria}

    def test_other_tournaments_items_never_apply(self, league):
        InspectionCustomItemFactory()
        assert checklist_for(league, "entry_sk")[1] == []


@pytest.mark.django_db
class TestInspectionForm:
    def test_check_and_notice_appear_and_the_notice_never_blocks_a_pass(
        self, inspector_client, league, profile
    ):
        check = InspectionCustomItemFactory(
            tournament=league.tournament, league=league, label="Team shirt worn"
        )
        InspectionCustomItemFactory(
            tournament=league.tournament, league=league, kind="notice", label="Lunch at noon"
        )
        team = TeamFactory(league=league)
        robot_url = url("soccer:robot_inspection", league, team_pk=team.pk, number=1)
        page = inspector_client.get(robot_url).content.decode()
        assert "Team shirt worn" in page and "Lunch at noon" in page
        assert page.count("crit_custom_") >= 1 and f"crit_{check.key}" in page
        resp = inspector_client.post(robot_url, {"result": "pass"})
        assert resp.status_code == 302
        # Only the check is recorded.
        keys = set(InspectionMeasurement.objects.values_list("criterion_key", flat=True))
        assert check.key in keys
        assert not any(k.startswith("custom_") and k != check.key for k in keys)

    def test_a_failed_check_contradicts_pass(self, inspector_client, league, profile):
        check = InspectionCustomItemFactory(tournament=league.tournament, league=league)
        team = TeamFactory(league=league)
        robot_url = url("soccer:robot_inspection", league, team_pk=team.pk, number=1)
        resp = inspector_client.post(robot_url, {"result": "pass", f"crit_{check.key}": "false"})
        assert resp.status_code == 400
        resp = inspector_client.post(robot_url, {"result": "fail", f"crit_{check.key}": "false"})
        assert resp.status_code == 302
        assert InspectionMeasurement.objects.get(criterion_key=check.key).passed is False

    def test_history_keeps_a_switched_off_check(self, inspector_client, league, profile):
        check = InspectionCustomItemFactory(
            tournament=league.tournament, league=league, label="Sticker on top"
        )
        team = TeamFactory(league=league)
        robot_url = url("soccer:robot_inspection", league, team_pk=team.pk, number=1)
        inspector_client.post(robot_url, {"result": "pass", f"crit_{check.key}": "true"})
        check.active = False
        check.save(update_fields=["active"])
        yesterday = Inspection.objects.get().inspection_date - datetime.timedelta(days=1)
        with unlogged_writes("test data: the inspection is moved to yesterday"):
            Inspection.objects.update(inspection_date=yesterday)
        history = inspector_client.get(robot_url, {"date": yesterday.isoformat()}).content.decode()
        assert "Sticker on top" in history
        today = inspector_client.get(robot_url).content.decode()
        assert "Sticker on top" not in today


@pytest.mark.django_db
class TestManagement:
    def test_host_adds_a_check_and_a_notice_and_both_are_audited(
        self, host_client, league, profile
    ):
        items_url = url("soccer:inspection_items", league)
        for kind, label in (("check", "Has a name tag"), ("notice", "Bring a charger")):
            resp = host_client.post(
                items_url,
                {"label": label, "kind": kind, "applies_to": "category", "scope": "league"},
            )
            assert resp.status_code == 302
        check = InspectionCustomItem.objects.get(label="Has a name tag")
        assert (check.league, check.category, check.is_check) == (league, "entry_sk", True)
        assert InspectionCustomItem.objects.get(label="Bring a charger").kind == "notice"
        entries = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(InspectionCustomItem),
            action=LogEntry.Action.CREATE,
        )
        assert entries.count() == 2
        assert {e.additional_data["tournament_id"] for e in entries} == {league.tournament_id}
        assert "Has a name tag" in host_client.get(items_url).content.decode()

    def test_host_can_scope_to_the_tournament_but_a_league_committee_cannot(
        self, host_client, league, profile
    ):
        resp = host_client.post(
            url("soccer:inspection_items", league),
            {"label": "Everywhere", "kind": "check", "applies_to": "all", "scope": "tournament"},
        )
        assert resp.status_code == 302
        item = InspectionCustomItem.objects.get()
        assert item.league_id is None and item.category == ""

    def test_committee_cannot_pick_the_tournament_scope(self, client, league, profile):
        user = UserFactory()
        StaffGrant.objects.create(user=user, tournament=league.tournament, role="soccer.committee")
        client.force_login(user)
        resp = client.post(
            url("soccer:inspection_items", league),
            {"label": "Everywhere", "kind": "check", "applies_to": "all", "scope": "tournament"},
        )
        assert resp.status_code == 400
        assert not InspectionCustomItem.objects.exists()

    def test_rename_and_switch_off(self, host_client, league, profile):
        item = InspectionCustomItemFactory(tournament=league.tournament, league=league)
        update = url("soccer:inspection_item_update", league, pk=item.pk)
        host_client.post(update, {"action": "rename", "label": "  New   text "})
        host_client.post(update, {"action": "toggle"})
        item.refresh_from_db()
        assert (item.label, item.active) == ("New text", False)
        assert host_client.post(update, {"action": "bogus"}).status_code == 400

    def test_an_item_of_another_league_is_not_reachable(self, host_client, league, profile):
        other = LeagueFactory(tournament=league.tournament, abbrev="OT")
        item = InspectionCustomItemFactory(tournament=league.tournament, league=other)
        resp = host_client.post(
            url("soccer:inspection_item_update", league, pk=item.pk), {"action": "toggle"}
        )
        assert resp.status_code == 404

    def test_a_league_without_a_profile_has_no_items_page(self, host_client, league):
        assert host_client.get(url("soccer:inspection_items", league)).status_code == 404


@pytest.mark.django_db
class TestSwitchOffStandardItems:
    def off_url(self, league):
        return url("soccer:inspection_standard_item", league)

    def test_switching_off_asks_first_and_names_the_item(self, host_client, league, profile):
        resp = host_client.post(self.off_url(league), {"key": "colors_ok", "action": "off"})
        assert resp.status_code == 200
        page = resp.content.decode()
        assert "rulebook" in page and "No visible yellow/blue" in page
        profile.refresh_from_db()
        assert profile.switched_off_keys == []

    def test_confirmed_switch_off_is_audited_and_listed(self, host_client, league, profile):
        host_client.post(
            self.off_url(league), {"key": "colors_ok", "action": "off", "confirm": "1"}
        )
        profile.refresh_from_db()
        assert profile.switched_off_keys == ["colors_ok"]
        entry = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(LeagueInspectionProfile),
            object_pk=str(profile.pk),
            action=LogEntry.Action.UPDATE,
        ).latest("pk")
        assert "colors_ok" in str(entry.changes_dict["switched_off_keys"])
        assert entry.additional_data["tournament_id"] == league.tournament_id
        page = host_client.get(url("soccer:inspection_items", league)).content.decode()
        assert "switched off for this league" in page and "Switch back on" in page

    def test_the_own_sport_committee_can_switch_off_but_the_other_sports_cannot(
        self, client, league, profile
    ):
        rescue_league = LeagueFactory(
            tournament=league.tournament, abbrev="RS", league_type="rescue"
        )
        LeagueInspectionProfileFactory(league=rescue_league, category="rescue", robots_per_team=1)
        body = {"key": "colors_ok", "action": "off", "confirm": "1"}

        def post_as(role, target):
            user = UserFactory()
            StaffGrant.objects.create(user=user, tournament=league.tournament, role=role)
            client.force_login(user)
            return client.post(self.off_url(target), body)

        assert post_as("rescue.committee", league).status_code in (403, 404)
        profile.refresh_from_db()
        assert profile.switched_off_keys == []
        assert post_as("soccer.committee", rescue_league).status_code in (403, 404)
        profile.refresh_from_db()
        assert profile.switched_off_keys == []
        assert post_as("soccer.committee", league).status_code == 302
        profile.refresh_from_db()
        assert profile.switched_off_keys == ["colors_ok"]

    def test_a_switched_off_item_leaves_the_form_but_stays_visible(
        self, inspector_client, host_client, league, profile
    ):
        host_client.post(
            self.off_url(league), {"key": "colors_ok", "action": "off", "confirm": "1"}
        )
        team = TeamFactory(league=league)
        robot_url = url("soccer:robot_inspection", league, team_pk=team.pk, number=1)
        page = inspector_client.get(robot_url).content.decode()
        assert "crit_colors_ok" not in page
        assert "Switched off for this league" in page

    def test_switching_back_on_is_audited_too(self, host_client, league, profile):
        host_client.post(
            self.off_url(league), {"key": "colors_ok", "action": "off", "confirm": "1"}
        )
        resp = host_client.post(self.off_url(league), {"key": "colors_ok", "action": "on"})
        assert resp.status_code == 302
        profile.refresh_from_db()
        assert profile.switched_off_keys == []
        assert (
            LogEntry.objects.filter(
                content_type=ContentType.objects.get_for_model(LeagueInspectionProfile),
                object_pk=str(profile.pk),
                action=LogEntry.Action.UPDATE,
            ).count()
            == 2
        )
        _, _, off = checklist_for(league, "entry_sk", with_switched_off=True)
        assert off == []

    def test_a_missing_key_is_a_400(self, host_client, league, profile):
        assert host_client.post(self.off_url(league), {"action": "off"}).status_code == 400

    def test_an_unknown_key_is_a_404(self, host_client, league, profile):
        resp = host_client.post(
            self.off_url(league), {"key": "nope", "action": "off", "confirm": "1"}
        )
        assert resp.status_code == 404

    def test_a_host_added_item_needs_no_confirmation(self, host_client, league, profile):
        item = InspectionCustomItemFactory(tournament=league.tournament, league=league)
        host_client.post(
            url("soccer:inspection_item_update", league, pk=item.pk), {"action": "toggle"}
        )
        item.refresh_from_db()
        assert item.active is False
