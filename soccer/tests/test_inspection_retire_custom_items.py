"""NB-57: the old host-added inspection items (model ``InspectionCustomItem``) are retired.

Statements are numbered as in ``status/10-RETIRE-CUSTOM-ITEMS.txt``.
"""

# ruff: noqa: F811 -- imported pytest fixtures are requested by name

import datetime

import pytest
from auditlog.models import LogEntry
from django.apps import apps as live_apps
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core.views import league as league_views
from soccer.models import Inspection, InspectionChecklistItem
from soccer.tests.test_inspection_views import (  # noqa: F401
    FULL_PASS,
    inspector_client,
    league_url,
    profile,
    robot_url,
    team,
)

BEFORE_DROP = [("soccer", "0067_merge_inspection_and_labels")]
DROP = "0068_delete_inspectioncustomitem"


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _leaf():
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def _table_exists():
    return "soccer_inspectioncustomitem" in connection.introspection.table_names()


@pytest.fixture
def at_before_drop():
    apps = _migrate(BEFORE_DROP)
    yield apps
    if _table_exists():
        apps.get_model("soccer", "InspectionCustomItem").objects.all().delete()
    _leaf()


def _world(apps, count=1):
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Custom = apps.get_model("soccer", "InspectionCustomItem")
    tournament = Tournament.objects.create(
        name="Open Cup",
        slug="open-cup",
        start_date="2026-01-01",
        end_date="2026-01-02",
        timezone="Europe/Berlin",
    )
    league = League.objects.create(
        tournament=tournament, name="Soccer Open", abbrev="SO", league_type="soccer", order=0
    )
    items = [
        Custom.objects.create(
            tournament=tournament,
            league=league if n % 2 == 0 else None,
            label=f"Spare battery {n}",
            kind="check",
        )
        for n in range(count)
    ]
    return Custom, items


# clause: NB-57.1
# clause: NB-57.2
@pytest.mark.django_db(transaction=True)
def test_model_and_table_are_gone():
    with pytest.raises(LookupError):
        live_apps.get_model("soccer", "InspectionCustomItem")
    assert not _table_exists()
    from soccer import models

    assert not hasattr(models, "InspectionCustomItem")


# clause: NB-57.3
# clause: NB-57.10
@pytest.mark.django_db(transaction=True)
def test_update_stops_naming_each_item_and_deletes_nothing(at_before_drop):
    Custom, _items = _world(at_before_drop, count=2)
    with pytest.raises(RuntimeError) as stopped:
        _migrate([("soccer", DROP)])
    message = str(stopped.value)
    assert "'Open Cup'" in message and "'Soccer Open'" in message
    assert "'all leagues'" in message
    assert "'Spare battery 0'" in message and "'Spare battery 1'" in message
    assert Custom.objects.count() == 2
    assert _table_exists()


# clause: NB-57.3
@pytest.mark.django_db(transaction=True)
def test_update_lists_a_sensible_number_then_says_how_many_more(at_before_drop):
    Custom, _items = _world(at_before_drop, count=23)
    with pytest.raises(RuntimeError) as stopped:
        _migrate([("soccer", DROP)])
    message = str(stopped.value)
    assert message.count("- tournament") == 20 and "and 3 more" in message
    assert Custom.objects.count() == 23


# clause: NB-57.2
# clause: NB-57.10
@pytest.mark.django_db(transaction=True)
def test_empty_table_is_dropped(at_before_drop):
    assert _table_exists()
    _migrate([("soccer", DROP)])
    assert not _table_exists()


# clause: NB-57.11
@pytest.mark.django_db(transaction=True)
def test_reversing_brings_back_the_empty_table():
    _leaf()
    assert not _table_exists()
    apps = _migrate(BEFORE_DROP)
    try:
        assert _table_exists()
        assert apps.get_model("soccer", "InspectionCustomItem").objects.count() == 0
    finally:
        _leaf()


# clause: NB-57.4
def test_unticking_a_league_no_longer_lists_custom_inspection_items():
    labels = " ".join(f"{one} {many}" for _accessor, one, many in league_views._SETUP_PARTS)
    assert "inspection" not in labels
    assert not any("custom" in accessor for accessor, _o, _m in league_views._SETUP_PARTS)


# clause: NB-57.5
@pytest.mark.django_db
def test_a_custom_key_item_is_an_ordinary_checklist_item(
    inspector_client, host_client, team, profile, tournament
):
    assert inspector_client.post(robot_url(team), FULL_PASS).status_code == 302
    record = Inspection.objects.get(robot__team=team)
    checklist = record.checklist_version.checklist
    item = InspectionChecklistItem.objects.create(
        checklist=checklist, key="custom_7", label="Added by the organizers", kind="bool"
    )
    url = reverse(
        "soccer:inspection_checklist_edit", kwargs={"slug": tournament.slug, "pk": checklist.pk}
    )
    # edit: relabel, keeping it on
    host_client.post(
        url, {"action": "update_item", "item": item.pk, "label": "Spare battery", "active": "1"}
    )
    item.refresh_from_db()
    assert item.label == "Spare battery" and item.active is True
    assert item.key == "custom_7"
    # switch off
    host_client.post(url, {"action": "update_item", "item": item.pk, "label": "Spare battery"})
    item.refresh_from_db()
    assert item.active is False
    # in the comparison, like any other item: on today's list it is "added in v2" ...
    item.active = True
    item.save()
    day = record.inspection_date.isoformat()
    page = inspector_client.get(robot_url(team), {"date": day, "compare": record.pk})
    assert page.status_code == 200 and "added in v2" in page.content.decode()
    assert "Spare battery" in page.content.decode()


# clause: NB-57.5
# clause: NB-57.6
@pytest.mark.django_db
def test_a_recorded_answer_on_a_custom_key_displays_unchanged(inspector_client, team, profile):
    first = inspector_client.get(robot_url(team))
    checklist = first.context["point"].checklist if "point" in first.context else None
    if checklist is None:
        checklist = profile.league.inspection_points.get().checklist
    InspectionChecklistItem.objects.create(
        checklist=checklist, key="custom_7", label="Spare battery packed", kind="bool"
    )
    post = {**FULL_PASS, "crit_custom_7": "true"}
    assert inspector_client.post(robot_url(team), post).status_code == 302
    record = Inspection.objects.get(robot__team=team)
    assert record.measurements.get(criterion_key="custom_7").value_bool is True
    record.inspection_date -= datetime.timedelta(days=1)
    record.save(update_fields=["inspection_date"])
    day = record.inspection_date.isoformat()
    version = record.checklist_version
    frozen = list(version.items)
    # switching the item off today must not change the record as recorded
    item = checklist.items.get(key="custom_7")
    item.active = False
    item.save()
    for query in ({"date": day}, {"date": day, "compare": record.pk}):
        response = inspector_client.get(robot_url(team), query)
        assert response.status_code == 200
        assert "Spare battery packed" in response.content.decode()
        rows = response.context["entries"][0]["crit_rows"]
        (row,) = [r for r in rows if getattr(r["crit"], "key", None) == "custom_7"]
        assert row["measurement"].value_bool is True
    version.refresh_from_db()
    assert version.items == frozen


# clause: NB-57.7
@pytest.mark.django_db
def test_history_written_for_a_custom_item_stays_readable(host_client, tournament):
    """Entries of the removed model keep their content type and text in the Activity log."""
    ctype, _ = ContentType.objects.get_or_create(app_label="soccer", model="inspectioncustomitem")
    entry = LogEntry.objects.create(
        content_type=ctype,
        object_pk="41",
        object_id=41,
        object_repr="Spare battery packed",
        action=LogEntry.Action.CREATE,
        changes={"label": ["None", "Spare battery packed"], "kind": ["None", "check"]},
        additional_data={"tournament_id": tournament.pk, "category": "setup"},
    )
    response = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    assert "Spare battery packed" in response.content.decode()
    assert LogEntry.objects.filter(pk=entry.pk).exists()


# clause: NB-57.8
def test_registries_lost_the_custom_item_and_gained_nothing():
    from core.activity_tags import TAGS
    from core.tests.test_audit_scope import UNAUDITED
    from core.tests.test_no_db_only import ADMIN_ONLY

    for registry in (TAGS, ADMIN_ONLY, UNAUDITED):
        assert not [k for k in registry if "InspectionCustomItem" in str(k)]
