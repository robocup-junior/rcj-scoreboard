"""Inspection points (P-S11b, data part): derived from the profile's mode until stored, the
checklist a league works through, and the 0062 data step."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import LeagueFactory
from soccer.inspection_checklists import (
    checklist_for,
    points_for,
    seed_checklist,
    seed_league_checklist,
)
from soccer.models import InspectionPoint, LeagueInspectionProfile
from soccer.tests.factories import InspectionPointFactory, LeagueInspectionProfileFactory


@pytest.mark.django_db
class TestPointsFor:
    @pytest.mark.parametrize(
        "mode, moment, name",
        [
            ("once", "check_in", "Check-in"),
            ("daily", "each_morning", "Each morning"),
            ("every_game", "before_each_match", "Before each match"),
        ],
    )
    def test_a_league_without_points_derives_one_from_its_mode(self, league, mode, moment, name):
        LeagueInspectionProfileFactory(league=league, category="infrared", mode=mode)
        (point,) = points_for(league)
        assert (point.pk, point.moment, point.name, point.league) == (None, moment, name, league)
        assert not InspectionPoint.objects.exists()  # derived, never written

    def test_a_league_without_a_profile_has_no_point(self, league):
        assert points_for(league) == []

    def test_stored_points_win_and_keep_their_order(self, league):
        LeagueInspectionProfileFactory(league=league, category="infrared", mode="once")
        late = InspectionPointFactory(league=league, name="Late", moment="custom", order=2)
        early = InspectionPointFactory(league=league, name="Early", order=1)
        assert points_for(league) == [early, late]

    def test_other_leagues_points_are_not_mixed_in(self, league):
        LeagueInspectionProfileFactory(league=league, category="infrared")
        InspectionPointFactory(league=LeagueFactory(tournament=league.tournament, abbrev="X"))
        assert [p.pk for p in points_for(league)] == [None]


@pytest.mark.django_db
class TestChecklistFor:
    def test_none_while_the_tournament_has_no_checklist(self, league):
        LeagueInspectionProfileFactory(league=league, category="infrared")
        assert checklist_for(league) is None

    def test_the_first_points_checklist_comes_first(self, league):
        LeagueInspectionProfileFactory(league=league, category="infrared")
        seed_league_checklist(league, "infrared")
        chosen = seed_checklist(league.tournament, "vision", "Chosen")
        InspectionPointFactory(league=league, checklist=chosen)
        assert checklist_for(league) == chosen

    def test_then_the_leagues_own_checklist(self, league):
        LeagueInspectionProfileFactory(league=league, category="infrared")
        seed_checklist(league.tournament, "infrared")
        own = seed_league_checklist(league, "infrared")
        assert checklist_for(league) == own

    def test_then_the_tournaments_checklist_of_the_profiles_category(self, league):
        LeagueInspectionProfileFactory(league=league, category="infrared")
        seed_checklist(league.tournament, "vision")
        shared = seed_checklist(league.tournament, "infrared")
        assert checklist_for(league) == shared

    def test_a_point_without_a_checklist_falls_through(self, league):
        LeagueInspectionProfileFactory(league=league, category="infrared")
        InspectionPointFactory(league=league, checklist=None)
        shared = seed_checklist(league.tournament, "infrared")
        assert checklist_for(league) == shared


BEFORE = [("core", "0056_league_tiebreak_order"), ("soccer", "0061_remove_module_type")]
AFTER = [("core", "0056_league_tiebreak_order"), ("soccer", "0062_inspection_points")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
class TestMigration0062:
    def _world(self, apps):
        Tournament = apps.get_model("core", "Tournament")
        League = apps.get_model("core", "League")
        Team = apps.get_model("core", "Team")
        Profile = apps.get_model("soccer", "LeagueInspectionProfile")
        Robot = apps.get_model("soccer", "Robot")
        Inspection = apps.get_model("soccer", "Inspection")
        tournament = Tournament.objects.create(
            name="T", slug="t", start_date="2026-01-01", end_date="2026-01-02"
        )
        leagues = {}
        for order, mode in enumerate(("once", "daily", "every_game")):
            league = League.objects.create(
                tournament=tournament, name=mode, abbrev=mode[:2], league_type="soccer", order=order
            )
            Profile.objects.create(league=league, category="infrared", mode=mode)
            team = Team.objects.create(league=league, name=f"Team {mode}", country="DE")
            robot = Robot.objects.create(team=team, number=1)
            Inspection.objects.create(robot=robot, inspection_date="2026-01-01", result="pass")
            leagues[mode] = league
        return tournament, leagues

    def test_each_profile_gets_one_point_matching_its_mode(self, old_apps):
        tournament, leagues = self._world(old_apps)
        other = old_apps.get_model("core", "Tournament").objects.create(
            name="Other", slug="o", start_date="2026-01-01", end_date="2026-01-02"
        )

        new_apps = _migrate(AFTER)

        Point = new_apps.get_model("soccer", "InspectionPoint")
        rows = {p.league_id: (p.moment, p.name, p.checklist_id) for p in Point.objects.all()}
        assert rows == {
            leagues["once"].pk: ("check_in", "Check-in", None),
            leagues["daily"].pk: ("each_morning", "Each morning", None),
            leagues["every_game"].pk: ("before_each_match", "Before each match", None),
        }
        entries = LogEntry.objects.filter(
            additional_data__migration="soccer.0062_inspection_points"
        )
        assert [e.additional_data["tournament_id"] for e in entries] == [tournament.pk]
        assert entries[0].changes["Inspection points"] == ["0", "3"]
        assert other.pk not in {e.additional_data["tournament_id"] for e in entries}
        # `mode` stays for its readers.
        profile = new_apps.get_model("soccer", "LeagueInspectionProfile").objects.get(
            league_id=leagues["daily"].pk
        )
        assert profile.mode == "daily"

    def test_the_checklist_is_the_leagues_own_else_the_categorys(self, old_apps):
        tournament, leagues = self._world(old_apps)
        Checklist = old_apps.get_model("soccer", "InspectionChecklist")
        shared = Checklist.objects.create(
            tournament=tournament, name="Shared", league_type="soccer", template_key="infrared"
        )
        own = Checklist.objects.create(
            tournament=tournament, name="daily checklist", league_type="soccer"
        )

        new_apps = _migrate(AFTER)

        Point = new_apps.get_model("soccer", "InspectionPoint")
        chosen = {p.league_id: p.checklist_id for p in Point.objects.all()}
        assert chosen[leagues["daily"].pk] == own.pk
        assert chosen[leagues["once"].pk] == shared.pk
        assert chosen[leagues["every_game"].pk] == shared.pk

    def test_inspections_are_tied_to_the_current_version_of_their_checklist(self, old_apps):
        tournament, leagues = self._world(old_apps)
        Checklist = old_apps.get_model("soccer", "InspectionChecklist")
        Item = old_apps.get_model("soccer", "InspectionChecklistItem")
        shared = Checklist.objects.create(
            tournament=tournament, name="Shared", league_type="soccer", template_key="infrared"
        )
        Item.objects.create(checklist=shared, key="weight_g", label="Weight", kind="number")

        new_apps = _migrate(AFTER)

        Inspection = new_apps.get_model("soccer", "Inspection")
        Version = new_apps.get_model("soccer", "InspectionChecklistVersion")
        (version,) = Version.objects.all()  # one version for the one checklist
        assert version.number == 1 and version.items[0]["label"] == "Weight"
        assert set(Inspection.objects.values_list("checklist_version_id", flat=True)) == {
            version.pk
        }
        entry = LogEntry.objects.get(additional_data__migration="soccer.0062_inspection_points")
        assert entry.changes["Inspections tied to a checklist version"] == ["0", "3"]
        assert entry.changes["Checklist versions written"] == ["0", "1"]

    def test_the_frozen_hash_matches_the_live_one(self, old_apps):
        """The migration's copy of the content hash must equal ``content_hash()`` today."""
        tournament, _ = self._world(old_apps)
        Checklist = old_apps.get_model("soccer", "InspectionChecklist")
        Item = old_apps.get_model("soccer", "InspectionChecklistItem")
        shared = Checklist.objects.create(
            tournament=tournament, name="Shared", league_type="soccer", template_key="infrared"
        )
        Item.objects.create(
            checklist=shared, key="v", label="Voltage", kind="battery", limit=12.5, position=1
        )
        Item.objects.create(
            checklist=shared, key="w", label="Weight", kind="number", unit="g", position=0
        )

        new_apps = _migrate(AFTER)

        from soccer.models import InspectionChecklist

        version = new_apps.get_model("soccer", "InspectionChecklistVersion").objects.get()
        assert version.content_hash == InspectionChecklist.objects.get(pk=shared.pk).content_hash()
