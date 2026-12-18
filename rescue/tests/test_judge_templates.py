"""The site library of judge screen templates: what a site admin may save, copy and delete."""

import copy
import json

import pytest
from django.urls import reverse

from rescue.judge import screen
from rescue.judge.models import RescueJudgeScreen, RescueJudgeScreenTemplate
from rescue.judge.template_views import without_links
from rescue.rules import library
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db

LIBRARY = reverse("rescue_judge_templates:library")
LINE = "Rescue Line 2026"


def edit_url(row):
    return reverse("rescue_judge_templates:library_edit", kwargs={"pk": row.pk})


def row_of(name=LINE):
    library.load_bundled_templates()
    return RescueJudgeScreenTemplate.objects.get(name=name)


def facts(row, **changes):
    """The editor's form data for ``row``: its facts and its layout as JSON."""
    layout = changes.pop("layout", row.layout)
    return {
        "name": row.name,
        "league_type": row.league_type,
        "year": row.year,
        "variant": row.variant,
        "notes": row.notes,
        "layout_json": layout if isinstance(layout, str) else json.dumps(layout),
        **changes,
    }


def test_the_first_visit_loads_the_bundled_templates(admin_client):
    assert not RescueJudgeScreenTemplate.objects.exists()

    html = admin_client.get(LIBRARY).content.decode()

    assert set(RescueJudgeScreenTemplate.objects.values_list("name", flat=True)) == set(
        library.bundled_template_names()
    )
    assert LINE in html


def test_saving_stores_the_layout_and_its_hash(admin_client):
    row = row_of()
    layout = copy.deepcopy(row.layout)
    layout["blocks"][0]["label"] = "Changed on purpose"

    response = admin_client.post(edit_url(row), facts(row, layout=layout, notes="Edited"))

    row.refresh_from_db()
    assert response.status_code == 302
    assert row.notes == "Edited"
    assert row.layout["blocks"][0]["label"] == "Changed on purpose"
    assert row.source_hash == screen.layout_hash(row.layout)


def test_links_in_a_templates_layout_are_cleared(admin_client):
    row = row_of()
    layout = copy.deepcopy(row.layout)
    layout["blocks"][0]["link"] = {"input": "in_exit"}
    layout["blocks"][1]["origin"] = "stage"  # nothing in a template was added in a stage
    layout["chips"][0]["link"] = {"element_type": "ramp"}
    assert without_links(layout)[1] == 2

    admin_client.post(edit_url(row), facts(row, layout=layout))

    row.refresh_from_db()
    assert all(b["link"] is None and "origin" not in b for b in row.layout["blocks"])
    assert all(c["link"] is None for c in row.layout["chips"])


@pytest.mark.parametrize(
    ("layout", "problem"),
    [
        ("{not json", "not valid JSON"),
        ('{"format": "other"}', "not in the judge screen format"),
        ('{"format": "rcj-judge-screen", "version": 3}', "version 3"),
        ('{"format": "rcj-judge-screen", "version": 2}', "no arrangement"),
    ],
)
def test_a_layout_the_site_cannot_read_is_refused_and_nothing_is_saved(
    admin_client, layout, problem
):
    row = row_of()
    before = row.layout

    response = admin_client.post(edit_url(row), facts(row, layout=layout, notes="Lost"))

    row.refresh_from_db()
    assert response.status_code == 400
    assert problem in response.context["form"].errors["layout_json"][0]
    assert row.layout == before and row.notes != "Lost"


def test_a_bundled_name_is_refused_for_a_new_or_renamed_template_but_kept_by_its_own_row(
    admin_client,
):
    row = row_of()
    admin_client.post(LIBRARY, {"action": "create", "name": "Mine", "league_type": "line"})
    mine = RescueJudgeScreenTemplate.objects.get(name="Mine")

    admin_client.post(LIBRARY, {"action": "create", "name": LINE.upper(), "league_type": "line"})
    refused = admin_client.post(LIBRARY, {"action": "create", "name": LINE, "league_type": "line"})
    renamed = admin_client.post(edit_url(mine), facts(mine, name="Rescue Maze 2026"))
    kept = admin_client.post(edit_url(row), facts(row, notes="Still bundled"))

    assert refused.status_code == 302
    assert RescueJudgeScreenTemplate.objects.filter(name__iexact=LINE).count() == 1
    assert renamed.status_code == 400
    mine.refresh_from_db()
    assert mine.name == "Mine"
    assert kept.status_code == 302


def test_loading_the_bundled_templates_never_takes_an_admins_row(admin_client):
    admin_client.get(LIBRARY)
    admin_client.post(LIBRARY, {"action": "create", "name": "Mine", "league_type": "line"})
    mine = RescueJudgeScreenTemplate.objects.get(name="Mine")
    count = RescueJudgeScreenTemplate.objects.count()

    admin_client.post(LIBRARY, {"action": "load"})

    mine.refresh_from_db()
    assert RescueJudgeScreenTemplate.objects.count() == count
    assert mine.layout == screen.empty() and mine.source_hash == screen.layout_hash(mine.layout)


def test_a_copy_has_the_layout_and_a_name_no_bundled_template_has(admin_client):
    row = row_of()

    admin_client.post(reverse("rescue_judge_templates:library_copy", kwargs={"pk": row.pk}))
    admin_client.post(reverse("rescue_judge_templates:library_copy", kwargs={"pk": row.pk}))

    copies = RescueJudgeScreenTemplate.objects.filter(name__startswith="Copy of")
    assert sorted(c.name for c in copies) == [f"Copy of {LINE}", f"Copy of {LINE} (2)"]
    assert all(c.layout == row.layout and c.source_hash == row.source_hash for c in copies)


def test_deleting_a_template_leaves_the_stages_that_copied_it_their_screens(admin_client):
    row = row_of()
    stage = _run_stage()
    mine = RescueJudgeScreen.objects.create(stage=stage, layout=row.layout, template=row)

    admin_client.post(LIBRARY, {"action": "delete", "template": row.pk})

    mine.refresh_from_db()
    assert not RescueJudgeScreenTemplate.objects.filter(pk=row.pk).exists()
    assert mine.template is None and mine.layout == row.layout


def test_template_for_loads_a_missing_bundled_template_and_prefers_it_to_an_admins(admin_client):
    from rescue.rules.service import rule_set_for

    rule_set = rule_set_for(_run_stage())
    mine = RescueJudgeScreenTemplate.objects.create(
        name="Our own",
        league_type=rule_set.league_type,
        year=rule_set.year,
        variant=rule_set.variant,
        layout=screen.empty(),
    )
    found = library.template_for(rule_set)  # the table is not empty, the bundled one is missing
    assert found.name == LINE and found.pk != mine.pk
    found.notes = "edited by the admin"
    found.save()
    assert library.template_for(rule_set).notes == "edited by the admin"


def test_a_template_another_stage_just_created_is_not_an_error(monkeypatch):
    from django.db.models import QuerySet

    # the lookup runs before the other creator's row lands: it finds nothing, the insert collides
    library.load_bundled_templates(only=LINE)
    monkeypatch.setattr(QuerySet, "first", lambda self: None)
    assert library.load_bundled_templates(only=LINE) == 0
    assert RescueJudgeScreenTemplate.objects.filter(name=LINE).count() == 1
