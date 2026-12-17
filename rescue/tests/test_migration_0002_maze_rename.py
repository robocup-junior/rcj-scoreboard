"""``rescue/0002`` renames a library Maze rule set still called "Rescue Maze 2026" to the bundled name
"Rescue Maze 2026/2027" in place, so loading the bundled library finds it and adds no second row.
Run with ``-m sweep`` (the migration tests are nightly)."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("rescue", "0001_initial")]
AFTER = [("rescue", "0002_map_builder_tiles_element_types_layouts")]
OLD, NEW = "Rescue Maze 2026", "Rescue Maze 2026/2027"


def migrate(target):
    executor = MigrationExecutor(connection)
    executor.migrate(target)
    return MigrationExecutor(connection).loader.project_state(target).apps


def seed(apps, *, with_new=False):
    """A library row under the old name and a tournament copy of it, as the old release left them."""
    Tournament = apps.get_model("core", "Tournament")
    RuleSet = apps.get_model("rescue", "RescueRuleSet")
    tournament = Tournament.objects.create(
        name="Open", slug="open", start_date="2026-05-01", end_date="2026-05-02"
    )
    fields = {"league_type": "maze", "kind": "standard", "year": 2026, "definition": {"name": OLD}}
    site = RuleSet.objects.create(name=OLD, notes="old notes", **fields)
    copy = RuleSet.objects.create(name=OLD, tournament=tournament, source=site, **fields)
    if with_new:
        RuleSet.objects.create(name=NEW, **{**fields, "definition": {"name": NEW}})
    return tournament.pk, site.pk, copy.pk


def test_the_library_row_is_renamed_in_place_its_copy_stays_linked_and_loading_adds_no_row():
    apps = migrate(BEFORE)
    tournament_id, site_pk, copy_pk = seed(apps)
    apps = migrate(AFTER)
    RuleSet = apps.get_model("rescue", "RescueRuleSet")
    library = RuleSet.objects.filter(tournament__isnull=True)
    assert [(r.pk, r.name, r.definition["name"]) for r in library] == [(site_pk, NEW, NEW)]
    assert "2027" in library.get().notes
    assert RuleSet.objects.get(pk=copy_pk).source_id == site_pk
    entry = LogEntry.objects.get(additional_data__migration__startswith="rescue.0002")
    assert entry.additional_data["tournament_id"] == tournament_id
    assert entry.changes == {"Library rule set the Maze copies came from": [OLD, NEW]}

    from rescue.rules import library as rule_library

    rule_library.load_bundled(only=NEW)
    from rescue.rules.models import RescueRuleSet

    assert (
        RescueRuleSet.objects.filter(
            tournament__isnull=True, name__startswith="Rescue Maze 2026"
        ).count()
        == 1
    )

    apps = migrate(BEFORE)
    assert apps.get_model("rescue", "RescueRuleSet").objects.get(pk=site_pk).name == OLD
    migrate(AFTER)


def test_a_library_that_already_has_the_new_name_is_left_alone():
    apps = migrate(BEFORE)
    seed(apps, with_new=True)
    apps = migrate(AFTER)
    names = sorted(
        apps.get_model("rescue", "RescueRuleSet")
        .objects.filter(tournament__isnull=True)
        .values_list("name", flat=True)
    )
    assert names == [OLD, NEW]
    migrate(AFTER)
