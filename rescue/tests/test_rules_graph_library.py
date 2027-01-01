"""The bundled rule sets and the site library: each bundled set reads, checks and dry-runs with no
error and no note but its known unbound inputs (their scores are the rules' own data, not pinned
here); loading, copies and the default."""

import importlib
import json

import pytest
from auditlog.models import LogEntry
from django.apps import apps
from django.urls import reverse

from core.rule_graph import model
from core.rule_graph.dryrun import graph_problems
from core.tests.factories import TournamentFactory
from rescue.models import RescueTileDesign
from rescue.rules import library
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import unusable_reason
from rescue.tests.rules_helpers import messages

pytestmark = pytest.mark.django_db

ENTRIES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
LINE = "Rescue Line 2027"
#: The inputs a bundled set leaves unlinked to the judge screen (their "no-binds" notes).
UNBOUND = {
    LINE: {"list1", "ticks1", "time1"},
    "Rescue Maze 2027": {"time1"},
}


@pytest.mark.sweep
@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_a_bundled_rule_set_reads_and_checks_with_no_note_but_its_known_unbound_inputs(entry):
    graph = entry["definition"]
    assert graph["name"] == entry["name"]
    model.read(graph)
    assert unusable_reason(graph) is None
    unbound = UNBOUND.get(entry["name"], set())
    # A cleared or unknown bind is a "bind-cleared" note, a missing one "no-binds": both fail here.
    assert {(p.code, *p.nodes) for p in graph_problems(graph)} == {
        ("no-binds", node) for node in unbound
    }


def test_loading_rebuilds_a_row_stored_in_another_version():
    library.load_bundled()
    row = library.library_rows().get(name=LINE)
    row.definition = {**row.definition, "version": 3}
    row.save()
    assert library.load_bundled() == 1
    row.refresh_from_db()
    assert row.definition["version"] == model.VERSION


def test_the_default_is_the_bundled_row_never_a_copy_or_a_draft(admin_client):
    library.load_bundled()
    original = library.library_rows().get(name=LINE)
    admin_client.post(reverse("rescue_rules:library_copy", kwargs={"pk": original.pk}))
    RescueRuleSet.objects.create(
        name="A first draft", league_type="line", kind="standard", year=2026, definition={}
    )
    assert library.default_for("line") == original


def test_the_library_year_is_set_on_create_and_changed_without_touching_anything_else(
    admin_client,
):
    url = reverse("rescue_rules:library")
    new = {"action": "create", "name": "Regional", "league_type": "line"}
    admin_client.post(url, {**new, "year": "1999"})
    assert not library.library_rows().exists()
    admin_client.post(url, {**new, "year": "2031"})
    row = library.library_rows().get()
    assert row.year == 2031
    copy = library.copy_one(row, TournamentFactory())
    before = (row.name, row.definition, row.layout, row.current_version().content_hash)

    edit = reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})
    post = {"action": "year", "year": "2032", "base_year": "2031"}
    assert admin_client.post(edit, post).status_code == 302
    stale = admin_client.post(edit, {**post, "year": "2033"})
    assert stale.status_code == 409 and stale.context["year_form"]["value"] == "2033"
    assert "Nothing was saved" in stale.context["year_form"]["error"]
    assert b"data-stale-reload" in stale.content
    assert admin_client.post(edit, {**post, "year": "x"}).status_code == 400

    row.refresh_from_db()
    copy.refresh_from_db()
    assert row.year == 2032 and copy.year == 2031
    assert (row.name, row.definition, row.layout, row.current_version().content_hash) == before
    assert row.versions.count() == 1


def test_a_bundled_rule_set_refuses_a_posted_year(admin_client):
    library.load_bundled(only=LINE)
    row = library.library_rows().get()
    edit = reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})
    post = {"action": "year", "year": "2040", "base_year": str(row.year)}
    assert admin_client.post(edit, post).status_code == 403
    assert library.library_rows().get().year == row.year
    assert "year_form" not in admin_client.get(edit).context


def test_new_on_the_site_library_refuses_a_bundled_name_but_takes_another(admin_client):
    url = reverse("rescue_rules:library")
    for name in library.bundled_names():
        resp = admin_client.post(
            url, {"action": "create", "name": name, "league_type": "maze"}, follow=True
        )
        assert "bundled rule set's name" in messages(resp), name
    assert not RescueRuleSet.objects.filter(tournament=None).exists()
    resp = admin_client.post(url, {"action": "create", "name": "Regional", "league_type": "line"})
    assert resp.status_code == 302 and library.library_rows().get().name == "Regional"


def test_the_load_action_fills_an_empty_library_with_the_bundled_sets(admin_client):
    assert not library.library_rows().exists()
    admin_client.post(reverse("rescue_rules:library"), {"action": "load"})
    assert library.library_rows().count() == len(ENTRIES)


def test_a_library_post_without_an_action_is_a_400(admin_client):
    assert admin_client.post(reverse("rescue_rules:library")).status_code == 400


@pytest.mark.sweep
def test_a_new_maze_stage_starts_with_the_maze_2027_rules():
    assert library.default_for("maze").name == "Rescue Maze 2027"


def test_deleting_a_library_rule_set_keeps_the_tournament_copies_and_they_lose_only_the_link(
    client, admin_user
):
    from core.tests.factories import StageFactory
    from rescue.rules.models import RescueStageRules

    library.load_bundled()
    site = RescueRuleSet.objects.get(tournament__isnull=True, name=LINE)
    tournament = TournamentFactory()
    copy = library.copy_to_tournament([site], tournament)[0]
    stage = StageFactory(league__tournament=tournament, league_app="rescue", stage_type="line")
    RescueStageRules.objects.update_or_create(stage=stage, defaults={"rule_set": copy})
    client.force_login(admin_user)

    # A stage scores with the copy, never the library row: the delete always works.
    client.post(reverse("rescue_rules:library"), {"action": "delete", "rule_set": site.pk})

    assert not RescueRuleSet.objects.filter(pk=site.pk).exists()
    kept = RescueRuleSet.objects.get(pk=copy.pk)
    assert (kept.source, kept.definition) == (None, copy.definition)
    assert RescueStageRules.objects.get(stage=stage).rule_set == kept


@pytest.mark.sweep
@pytest.mark.parametrize(("limit", "after"), [(300, 480), (240, 240)])
def test_0009_changes_a_library_value_only_while_it_is_still_the_old_one(limit, after):
    migration = importlib.import_module("rescue.migrations.0009_judge_screens")
    row = library.default_for("maze")
    time = next(n for n in row.definition["nodes"] if n["id"] == "time1")
    time["settings"]["limit"] = limit
    row.save()
    migration.update_library_rows(apps, None)
    row.refresh_from_db()
    assert (
        next(n for n in row.definition["nodes"] if n["id"] == "time1")["settings"]["limit"] == after
    )


@pytest.mark.sweep
def test_0009_labels_the_library_tiles_of_the_2026_line_rules_for_the_2027_ones_and_back():
    migration = importlib.import_module("rescue.migrations.0009_judge_screens")
    old = "Rescue Line 2026"
    before = {"Gap": [old, "Mine"], "Entry only": ["Rescue Line Entry 2026"], "Plain": []}
    for name, labels in before.items():
        RescueTileDesign.objects.create(name=name, kind="drawing", labels=labels)

    def labels():
        return dict(RescueTileDesign.objects.filter(name__in=before).values_list("name", "labels"))

    migration.label_tiles_for_2027(apps, None)
    assert labels() == {**before, "Gap": [old, "Mine", LINE]}
    migration.drop_2027_label(apps, None)
    assert labels() == before


def _limit(row):
    row.refresh_from_db()
    return next(n for n in row.definition["nodes"] if n["id"] == "time1")["settings"]["limit"]


@pytest.mark.sweep
def test_0009_raises_the_2026_time_limits_in_the_library_and_tournament_copies_and_back():
    migration = importlib.import_module("rescue.migrations.0009_judge_screens")
    definition = {"nodes": [{"id": "time1", "type": "time", "settings": {"limit": 300}}]}
    site = RescueRuleSet.objects.create(
        name="Rescue Line 2026", league_type="line", year=2026, definition=definition
    )
    tournament = TournamentFactory()
    copy = library.copy_one(site, tournament)
    again = library.copy_one(copy, tournament)
    own = library.copy_one(site, tournament)
    own.definition["nodes"][0]["settings"]["limit"] = 240
    own.save()
    rows = (site, copy, again, own)

    migration.raise_clock_limits(apps, None)
    migration.raise_clock_limits(apps, None)
    assert [_limit(r) for r in rows] == [480, 480, 480, 240]
    entry = LogEntry.objects.get(additional_data__migration="rescue.0009_judge_screens")
    assert entry.object_id == tournament.pk and len(entry.changes) == 2
    migration.lower_clock_limits(apps, None)
    assert [_limit(r) for r in rows] == [300, 300, 300, 240]


@pytest.mark.sweep
def test_0009_takes_the_exit_gate_out_of_the_librarys_entry_rules_and_back():
    migration = importlib.import_module("rescue.migrations.0009_judge_screens")
    row = library.default_for("line", "entry")
    bundled = row.definition

    def ids():
        row.refresh_from_db()
        return [n["id"] for n in row.definition["nodes"]]

    migration.restore_entry_rules(apps, None)
    assert "c_last.out" in ids()
    copy = library.copy_one(row, TournamentFactory())
    migration.update_entry_rules(apps, None)
    migration.update_entry_rules(apps, None)
    ids()
    assert row.definition == bundled
    copy.refresh_from_db()
    assert any(n["id"] == "c_last.out" for n in copy.definition["nodes"])
