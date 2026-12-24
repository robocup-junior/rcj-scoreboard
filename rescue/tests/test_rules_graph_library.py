"""The bundled rule sets and the site library: each bundled set reads, checks and dry-runs with no
error and no note but its known unbound inputs (their scores are the rules' own data, not pinned
here); loading, copies and the default."""

import importlib
import json

import pytest
from django.apps import apps
from django.urls import reverse

from core.rule_graph import model
from core.rule_graph.dryrun import graph_problems
from core.tests.factories import UserFactory
from rescue.rules import library
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import rule_set_for, unusable_reason
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import messages, rules_stage, scored_run
from rescue.tests.views_helpers import _run_stage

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


@pytest.mark.sweep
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


@pytest.mark.sweep
def test_a_missing_default_is_loaded_without_resetting_edited_library_rows():
    library.load_bundled()
    edited = library.library_rows().get(name="Rescue Maze 2027")
    edited.definition = {**edited.definition, "name": "Edited"}
    edited.save()
    library.library_rows().filter(name=LINE).delete()
    assert rule_set_for(_run_stage()).name == LINE
    edited.refresh_from_db()
    assert edited.definition["name"] == "Edited"


@pytest.mark.sweep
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


@pytest.mark.sweep
def test_a_long_name_is_cut_before_the_copy_suffix_so_it_fits_and_differs():
    tournament = _run_stage().league.tournament
    limit = RescueRuleSet._meta.get_field("name").max_length
    taken = ["x" * limit]
    for _ in range(3):
        RescueRuleSet.objects.create(
            name=taken[-1], tournament=tournament, league_type="line", kind="standard", year=2026
        )
        taken.append(library.free_name(tournament, "x" * limit))
        assert taken[-1] not in taken[:-1] and len(taken[-1]) <= limit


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
    copy = library.copy_one(row, _run_stage().league.tournament)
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


@pytest.mark.sweep
def test_a_refused_library_load_writes_nothing(client):
    client.force_login(UserFactory())
    assert client.post(reverse("rescue_rules:library"), {"action": "load"}).status_code in (
        302,
        403,
    )
    assert not library.library_rows().exists()


def test_the_load_action_fills_an_empty_library_with_the_bundled_sets(admin_client):
    assert not library.library_rows().exists()
    admin_client.post(reverse("rescue_rules:library"), {"action": "load"})
    assert library.library_rows().count() == len(ENTRIES)


@pytest.mark.sweep
def test_load_bundled_leaves_a_stages_copy_of_a_bundled_name_alone():
    copy = rule_set_for(_run_stage())
    copy.definition = {**copy.definition, "name": "Mine"}
    copy.save()
    # Renamed, so the copy is the only row of the bundled name.
    original = library.library_rows().get(name=LINE)
    original.name = "Renamed"
    original.save()
    assert library.load_bundled(only=LINE) == 1
    copy.refresh_from_db()
    assert copy.definition["name"] == "Mine"
    assert library.library_rows().get(name=LINE).definition["name"] == LINE


def test_a_library_post_without_an_action_is_a_400(admin_client):
    assert admin_client.post(reverse("rescue_rules:library")).status_code == 400


@pytest.mark.sweep
def test_a_new_maze_stage_starts_with_the_maze_2027_rules():
    assert library.default_for("maze").name == "Rescue Maze 2027"


@pytest.mark.sweep
def test_the_site_rule_set_editor_has_no_problems_card_and_a_blocking_problem_still_refuses_the_save(
    client, admin_user
):
    import copy

    from core.rule_graph.model import content_hash

    library.load_bundled()
    row = RescueRuleSet.objects.filter(tournament__isnull=True).first()
    client.force_login(admin_user)
    url = reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})
    page = client.get(url).content.decode()
    assert "rg-problems-card" not in page and "data-rg-problems-template" not in page

    broken = copy.deepcopy(row.definition)
    broken["links"] = [k for k in broken["links"] if k["to"] != {"node": "final", "port": "score"}]
    refused = client.post(
        url,
        {"action": "save", "graph": json.dumps(broken), "base_hash": content_hash(row.definition)},
    )

    assert refused.status_code == 400
    html = refused.content.decode()
    assert "Not saved" in html and "rg-problems-card" not in html
    assert 'data-rg-node="final"' in html
    row.refresh_from_db()
    assert any(k["to"] == {"node": "final", "port": "score"} for k in row.definition["links"])


def test_deleting_a_library_rule_set_keeps_the_tournament_copies_and_they_lose_only_the_link(
    client, admin_user
):
    from core.tests.factories import StageFactory, TournamentFactory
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
def test_loading_the_bundle_updates_a_changed_rule_set_in_place_and_leaves_the_others():
    library.load_bundled()
    site = RescueRuleSet.objects.get(tournament__isnull=True, name=LINE)
    other = RescueRuleSet.objects.get(tournament__isnull=True, name="Rescue Maze 2027")
    stamp, pk = other.updated_at, site.pk
    site.definition = {**site.definition, "name": "Edited by a site admin"}
    site.save()

    written = library.load_bundled()

    assert written == 1  # the edited one; the unchanged ones are not written
    site.refresh_from_db()
    assert site.pk == pk
    assert site.definition == next(e for e in ENTRIES if e["name"] == LINE)["definition"]
    assert RescueRuleSet.objects.filter(name=LINE, tournament__isnull=True).count() == 1
    other.refresh_from_db()
    assert other.updated_at == stamp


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
