"""The bundled rule sets and the site library: each bundled set reads and dry-runs without an error
(their scores are the rules' own data, not pinned here); loading, copies and the default."""

import json

import pytest
from django.urls import reverse

from core.tests.factories import UserFactory
from rescue.rules import library
from rescue.rules.graph import model
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import rule_set_for, unusable_reason
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import messages, rules_stage, scored_run
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db

ENTRIES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
LINE = "Rescue Line 2026"


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_a_bundled_rule_set_reads_checks_and_dry_runs_without_an_error(entry):
    graph = entry["definition"]
    assert graph["name"] == entry["name"]
    model.read(graph)
    assert unusable_reason(graph) is None


def test_load_bundled_is_idempotent_and_leaves_a_stages_copy_and_a_library_copy_alone(admin_client):
    library.load_bundled()
    count = library.library_rows().count()
    original = library.library_rows().get(name=LINE)
    admin_client.post(reverse("rescue_rules:library_copy", kwargs={"pk": original.pk}))
    mine = library.library_rows().get(name=f"Copy of {LINE}")
    mine.definition = {**mine.definition, "name": "Mine"}
    mine.save()
    stage_copy = rule_set_for(_run_stage())
    stage_copy.definition = {**stage_copy.definition, "name": "Edited"}
    stage_copy.save()
    original.definition = {**original.definition, "name": "Edited"}
    original.save()

    assert library.load_bundled() == 1  # only the edited original is rebuilt
    admin_client.post(reverse("rescue_rules:library"), {"action": "load"})

    assert library.library_rows().count() == count + 1
    assert library.library_rows().get(name=LINE).definition["name"] == LINE
    mine.refresh_from_db()
    stage_copy.refresh_from_db()
    assert mine.definition["name"] == "Mine" and stage_copy.definition["name"] == "Edited"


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


def test_a_missing_default_is_loaded_without_resetting_edited_library_rows():
    library.load_bundled()
    edited = library.library_rows().get(name="Rescue Maze 2026")
    edited.definition = {**edited.definition, "name": "Edited"}
    edited.save()
    library.library_rows().filter(name=LINE).delete()
    assert rule_set_for(_run_stage()).name == LINE
    edited.refresh_from_db()
    assert edited.definition["name"] == "Edited"


def test_update_from_library_resets_a_copy_and_leaves_scores_alone():
    stage = rules_stage()
    run = scored_run(stage)
    copy = rule_set_for(stage)
    set_node(copy.definition, "bonus", value="9")
    copy.save()
    library.update_from_library(copy)
    copy.refresh_from_db()
    assert copy.definition == copy.source.definition
    run.refresh_from_db()
    assert run.score == 25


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


def test_the_site_library_is_for_site_admins(client):
    url = reverse("rescue_rules:library")
    client.force_login(UserFactory())
    assert client.get(url).status_code in (302, 403)
    assert client.post(url, {"action": "load"}).status_code in (302, 403)
    assert not library.library_rows().exists()


def test_a_library_post_without_an_action_is_a_400(admin_client):
    assert admin_client.post(reverse("rescue_rules:library")).status_code == 400
