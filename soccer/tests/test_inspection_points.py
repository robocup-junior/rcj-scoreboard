"""Inspection points (P-S11b, data part): derived from the profile's mode until stored, the
checklist a league works through, and the 0062 data step."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import LeagueFactory
from soccer.inspection_checklists import (
    checklist_for,
    point_for_recording,
    points_for,
    seed_checklist,
)
from soccer.models import LeagueInspectionProfile
from soccer.tests.factories import InspectionPointFactory, LeagueInspectionProfileFactory


@pytest.mark.django_db
class TestPointsFor:
    def test_a_league_without_points_has_none(self, league):
        assert points_for(league) == []

    def test_a_profile_alone_makes_no_point(self, league):
        LeagueInspectionProfileFactory(league=league, mode=None)
        assert points_for(league) == []
        assert LeagueInspectionProfile.objects.get(league=league).mode is None

    def test_stored_active_points_keep_their_order(self, league):
        late = InspectionPointFactory(league=league, name="Late", order=2)
        early = InspectionPointFactory(league=league, name="Early", order=1)
        InspectionPointFactory(league=league, name="Off", order=0, active=False)
        assert points_for(league) == [early, late]

    def test_other_leagues_points_are_not_mixed_in(self, league):
        mine = InspectionPointFactory(league=league)
        InspectionPointFactory(league=LeagueFactory(tournament=league.tournament, abbrev="X"))
        assert points_for(league) == [mine]

    @pytest.mark.parametrize(
        "moments, mode",
        [
            (("check_in",), "once"),
            (("each_morning",), "daily"),
            (("before_each_match",), "every_game"),
            (("check_in", "each_morning"), "daily"),
            (("check_in", "before_each_match"), "every_game"),
            ((), None),
        ],
    )
    def test_the_profile_mode_is_the_strictest_active_moment(self, league, moments, mode):
        profile = LeagueInspectionProfileFactory(league=league, mode=None)
        for i, moment in enumerate(moments):
            InspectionPointFactory(league=league, name=f"P{i}", moment=moment)
        InspectionPointFactory(league=league, name="Off", moment="before_each_match", active=False)
        assert profile.mode == mode


@pytest.mark.django_db
class TestPointForRecording:
    def test_a_match_uses_the_per_match_point_else_the_others(self, league):
        check_in = InspectionPointFactory(league=league, name="In", moment="check_in", order=0)
        per_match = InspectionPointFactory(
            league=league, name="Match", moment="before_each_match", order=1
        )
        assert point_for_recording(league, match=object()) == per_match
        assert point_for_recording(league) == check_in

    def test_only_a_per_match_point_serves_a_plain_inspection_too(self, league):
        per_match = InspectionPointFactory(league=league, name="M", moment="before_each_match")
        assert point_for_recording(league) == per_match

    def test_none_without_a_point(self, league):
        assert point_for_recording(league) is None


@pytest.mark.django_db
class TestChecklistFor:
    def test_none_without_a_point(self, league):
        assert checklist_for(league) is None

    def test_the_recording_points_checklist(self, league):
        chosen = seed_checklist(league.tournament, "vision", "Chosen")
        InspectionPointFactory(league=league, checklist=chosen)
        assert checklist_for(league) == chosen

    def test_a_point_without_a_checklist_has_none(self, league):
        InspectionPointFactory(league=league, checklist=None)
        seed_checklist(league.tournament, "infrared")
        assert checklist_for(league) is None

    def test_the_per_match_points_checklist_serves_a_match(self, league):
        a = seed_checklist(league.tournament, "vision", "A")
        b = seed_checklist(league.tournament, "infrared", "B")
        InspectionPointFactory(league=league, name="In", moment="check_in", checklist=a)
        InspectionPointFactory(league=league, name="M", moment="before_each_match", checklist=b)
        assert checklist_for(league) == a
        assert checklist_for(league, match=object()) == b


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
    # 0068 refuses to drop a table that still holds custom items (NB-57): clear them first.
    before = _migrate([("soccer", "0067_merge_inspection_and_labels")])
    before.get_model("soccer", "InspectionCustomItem").objects.all().delete()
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
        tournament, _leagues = self._world(old_apps)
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
        assert version.content_hash == InspectionChecklist(pk=shared.pk).content_hash()


BEFORE_63 = [("core", "0056_league_tiebreak_order"), ("soccer", "0062_inspection_points")]
AFTER_63 = [
    ("core", "0056_league_tiebreak_order"),
    ("soccer", "0063_inspection_profile_from_points"),
]
MIGRATION_63 = "soccer.0063_inspection_profile_from_points"


@pytest.fixture
def apps_at_62():
    apps = _migrate(BEFORE_63)
    yield apps
    # 0068 refuses to drop a table that still holds custom items (NB-57): clear them first.
    before = _migrate([("soccer", "0067_merge_inspection_and_labels")])
    before.get_model("soccer", "InspectionCustomItem").objects.all().delete()
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
class TestMigration0063:
    """The profile keeps only its robots: mode, category and switched-off keys become a point
    and a checklist of the league's own; recorded inspections point at them."""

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
        made = {}
        for order, (mode, category, league_type) in enumerate(
            (
                ("once", "infrared", "soccer"),
                ("every_game", "vision", "soccer"),
                ("daily", "rescue", "rescue"),
            )
        ):
            league = League.objects.create(
                tournament=tournament,
                name=f"L{order}",
                abbrev=f"L{order}",
                league_type=league_type,
                order=order,
            )
            profile = Profile.objects.create(
                league=league,
                category=category,
                mode=mode,
                switched_off_keys=["weight_g"] if category == "infrared" else [],
            )
            team = Team.objects.create(league=league, name=f"Team {order}", country="DE")
            robot = Robot.objects.create(team=team, number=1)
            inspection = Inspection.objects.create(
                robot=robot, inspection_date="2026-01-01", result="pass"
            )
            made[category] = (league, profile, inspection)
        return tournament, made

    def test_each_profile_gets_its_point_and_its_own_checklist(self, apps_at_62):
        _tournament, made = self._world(apps_at_62)
        new_apps = _migrate(AFTER_63)
        Point = new_apps.get_model("soccer", "InspectionPoint")
        rows = {
            p.league_id: (p.moment, p.name, p.checklist.name, p.checklist.template_key, p.active)
            for p in Point.objects.select_related("checklist")
        }
        assert rows == {
            made["infrared"][0].pk: ("check_in", "Check-in", "L0 checklist", "infrared", True),
            made["vision"][0].pk: (
                "before_each_match",
                "Before each match",
                "L1 checklist",
                "vision",
                True,
            ),
            made["rescue"][0].pk: ("each_morning", "Each morning", "L2 checklist", "rescue", True),
        }

    def test_switched_off_standard_items_stay_on_the_checklist_switched_off(self, apps_at_62):
        _, made = self._world(apps_at_62)
        league = made["infrared"][0]
        Custom = apps_at_62.get_model("soccer", "InspectionCustomItem")
        Custom.objects.create(
            tournament_id=league.tournament_id, league=league, label="Spare battery", kind="check"
        )
        Custom.objects.create(
            tournament_id=league.tournament_id, label="Tape off", kind="notice", category="vision"
        )

        new_apps = _migrate(AFTER_63)

        Item = new_apps.get_model("soccer", "InspectionChecklistItem")
        items = {i.key: i for i in Item.objects.filter(checklist__name="L0 checklist")}
        assert items["weight_g"].active is False and items["ball_zone_ok"].active is True
        custom = [i for i in items.values() if i.key.startswith("custom_")]
        assert [(i.label, i.kind) for i in custom] == [("Spare battery", "bool")]  # not "vision"
        vision = Item.objects.filter(checklist__name="L1 checklist", kind="notice")
        assert [i.label for i in vision] == ["Tape off"]

    def test_inspections_are_tied_to_the_point_and_a_checklist_version(self, apps_at_62):
        tournament, made = self._world(apps_at_62)
        new_apps = _migrate(AFTER_63)
        Inspection = new_apps.get_model("soccer", "Inspection")
        Point = new_apps.get_model("soccer", "InspectionPoint")
        for league, _profile, inspection in made.values():
            row = Inspection.objects.get(pk=inspection.pk)
            assert row.point_id == Point.objects.get(league_id=league.pk).pk
            assert row.checklist_version.checklist_id == row.point.checklist_id
        entry = LogEntry.objects.get(additional_data__migration=MIGRATION_63)
        assert entry.changes["Checklists made from the rulebook"] == ["0", "3"]
        assert entry.changes["Inspections tied to their point"] == ["0", "3"]
        assert entry.additional_data["tournament_id"] == tournament.pk

    def test_a_point_that_has_a_checklist_keeps_it(self, apps_at_62):
        tournament, made = self._world(apps_at_62)
        league = made["vision"][0]
        Checklist = apps_at_62.get_model("soccer", "InspectionChecklist")
        Point = apps_at_62.get_model("soccer", "InspectionPoint")
        mine = Checklist.objects.create(
            tournament=tournament, name="Mine", league_type="soccer", template_key="vision"
        )
        Point.objects.create(
            league=league, name="Before each match", moment="before_each_match", checklist=mine
        )

        new_apps = _migrate(AFTER_63)

        NewPoint = new_apps.get_model("soccer", "InspectionPoint")
        assert NewPoint.objects.get(league_id=league.pk).checklist_id == mine.pk
        Checklist = new_apps.get_model("soccer", "InspectionChecklist")
        assert not Checklist.objects.filter(name="L1 checklist").exists()
