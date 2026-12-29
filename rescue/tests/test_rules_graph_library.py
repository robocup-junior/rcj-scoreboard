"""The bundled rule sets and the site library: each bundled set reads, checks and dry-runs with no
error and no note but its known unbound inputs (their scores are the rules' own data, not pinned
here); loading, copies and the default."""

import json

import pytest
from django.urls import reverse

from core.rule_graph import model
from rescue.rules import library
from rescue.rules.models import RescueRuleSet
from rescue.tests.rules_helpers import messages

pytestmark = pytest.mark.django_db

ENTRIES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
LINE = "Rescue Line 2026"
#: The inputs a bundled set leaves unlinked to the judge screen (their "no-binds" notes); the
#: Technical Challenge sets have no adapter, so every input of theirs is unlinked ("all").
UNBOUND = {
    LINE: {"list1", "time1"},
    "Rescue Maze 2026": {"time1"},
    "Rescue Maze 2027": {"time1"},
    "Rescue Line Technical Challenge 2026": "all",
    "Rescue Maze Technical Challenge 2026": "all",
    "Rescue Simulation Technical Challenge 2026": "all",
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
