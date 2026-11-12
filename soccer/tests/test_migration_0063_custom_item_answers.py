"""W3-C6: answers recorded for the hosts' old custom inspection items (``custom_<pk>``) after
``0062`` and ``0063`` turned them into checklist items. Each test builds a league before
``0062``, migrates to today's schema and opens the robot's past day read-only, with and without
the comparison, to see whether the recorded answer is still shown."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

BEFORE = [("core", "0056_league_tiebreak_order"), ("soccer", "0061_remove_module_type")]
DAY = "2026-01-01"

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _leaf():
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    _leaf()


def _league_with_custom_answer(apps, *, custom_category, own_checklist):
    """One soccer league (infrared profile) and one inspection that recorded "Yes, pass" for a
    host-added check. Returns ``(inspection pk, custom key, custom label)``."""
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Team = apps.get_model("core", "Team")
    Profile = apps.get_model("soccer", "LeagueInspectionProfile")
    Custom = apps.get_model("soccer", "InspectionCustomItem")
    Checklist = apps.get_model("soccer", "InspectionChecklist")
    Item = apps.get_model("soccer", "InspectionChecklistItem")
    Robot = apps.get_model("soccer", "Robot")
    Inspection = apps.get_model("soccer", "Inspection")
    Measurement = apps.get_model("soccer", "InspectionMeasurement")
    tournament = Tournament.objects.create(
        name="T",
        slug="t",
        start_date="2026-01-01",
        end_date="2026-01-02",
        timezone="Europe/Berlin",
    )
    league = League.objects.create(
        tournament=tournament, name="L0", abbrev="L0", league_type="soccer", order=0
    )
    Profile.objects.create(league=league, category="infrared", mode="once", robots_per_team=1)
    if own_checklist:
        checklist = Checklist.objects.create(
            tournament=tournament,
            name="L0 checklist",
            league_type="soccer",
            template_key="infrared",
        )
        Item.objects.create(checklist=checklist, key="weight_g", label="Weight", kind="number")
    custom = Custom.objects.create(
        tournament=tournament,
        league=league,
        label="Spare battery packed",
        kind="check",
        category=custom_category,
    )
    team = Team.objects.create(league=league, name="Team 0", country="DE")
    robot = Robot.objects.create(team=team, number=1)
    inspection = Inspection.objects.create(robot=robot, inspection_date=DAY, result="pass")
    key = f"custom_{custom.pk}"
    Measurement.objects.create(
        inspection=inspection, criterion_key=key, value_bool=True, passed=True
    )
    return inspection.pk, key, custom.label


def _key(crit):
    return crit["key"] if isinstance(crit, dict) else crit.key


def _assert_answer_visible(client, inspection_pk, key, label):
    """The read-only day shows the recorded answer, and the comparison has a row for it."""
    from core.models import StaffGrant
    from core.tests.factories import UserFactory
    from soccer.models import Inspection

    inspection = Inspection.objects.select_related("robot__team__league__tournament").get(
        pk=inspection_pk
    )
    team = inspection.robot.team
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=team.league.tournament, role="soccer.inspector")
    client.force_login(user)
    url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": team.league.tournament.slug,
            "abbrev": team.league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )
    assert inspection.measurements.filter(criterion_key=key).exists()  # the data is kept

    for query in ({"date": DAY}, {"date": DAY, "compare": inspection_pk}):
        response = client.get(url, query)
        assert response.status_code == 200
        (entry,) = [e for e in response.context["entries"] if e["inspection"].pk == inspection_pk]
        rows = [row for row in entry["crit_rows"] if _key(row["crit"]) == key]
        assert rows, f"no row for the recorded answer {key} ({query})"
        assert rows[0]["measurement"] is not None and rows[0]["measurement"].value_bool is True
        assert label in response.content.decode()
        if "compare" in query:
            assert "comparison" in rows[0], "the comparison leaves the recorded answer out"


# W3-C6 claim 1 (status/09-W3-C6-CHECK.txt item 7): the league's own checklist existed before
# 0062, so 0062 pinned the inspection to it and 0063 added no host-added items to it.
@pytest.mark.xfail(
    strict=True, reason="W3-C6: recorded answers for old custom items hidden; fix pending"
)
def test_custom_answer_stays_visible_when_the_league_already_had_a_checklist(old_apps, client):
    pk, key, label = _league_with_custom_answer(old_apps, custom_category="", own_checklist=True)
    _leaf()
    _assert_answer_visible(client, pk, key, label)


# W3-C6 claim 2 (item 8): the check was for "vision"; the league's category is "infrared" now
# (changed after recording), so 0063 skipped it when it made the league's checklist.
@pytest.mark.xfail(
    strict=True, reason="W3-C6: recorded answers for old custom items hidden; fix pending"
)
def test_custom_answer_stays_visible_when_its_category_no_longer_matches(old_apps, client):
    pk, key, label = _league_with_custom_answer(
        old_apps, custom_category="vision", own_checklist=False
    )
    _leaf()
    _assert_answer_visible(client, pk, key, label)


def test_custom_answer_is_visible_in_the_ordinary_case(old_apps, client):
    """Control: an all-category check of a league with no checklist is copied and shown."""
    pk, key, label = _league_with_custom_answer(old_apps, custom_category="", own_checklist=False)
    _leaf()
    _assert_answer_visible(client, pk, key, label)
