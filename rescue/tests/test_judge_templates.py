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


def data_url(row):
    return reverse("rescue_judge_templates:library_edit_data", kwargs={"pk": row.pk})


def post_json(client, row, body):
    return client.post(data_url(row), json.dumps(body), content_type="application/json")


def save_body(row, **changes):
    """The body of a Save of the designer as the page opened ``row``."""
    return {"action": "save", "layout": copy.deepcopy(row.layout), **changes}


def page_context(row):
    """What the designer page is given (the view's context; the markup is the designer template's)."""
    from django.test import RequestFactory

    from rescue.judge.template_views import LibraryEditView

    view = LibraryEditView()
    view.setup(RequestFactory().get(edit_url(row)), pk=row.pk)
    return view.get_context_data()


def tile(layout, ref, device="land", page="scoring"):
    return next(t for t in layout["layouts"][page][device] if t["ref"] == ref)


def test_the_first_visit_loads_the_bundled_templates(admin_client):
    assert not RescueJudgeScreenTemplate.objects.exists()

    html = admin_client.get(LIBRARY).content.decode()

    assert set(RescueJudgeScreenTemplate.objects.values_list("name", flat=True)) == set(
        library.bundled_template_names()
    )
    assert LINE in html


@pytest.mark.parametrize("name", [n for n in library.bundled_template_names()])
def test_the_designer_gets_every_bundled_template_and_its_preview_has_no_to_dos(admin_client, name):
    row = row_of(name)

    page = page_context(row)
    design = page["design"]
    preview = post_json(admin_client, row, {**save_body(row), "action": "preview"}).json()

    assert page["template"] == row and page["rule_set"] is not None
    assert design["mode"] == "library" and design["facts"]["name"] == name
    assert design["urls"]["data"] == data_url(row) and page["list_url"] == LIBRARY
    assert design["shared"] == 0  # no stage is re-scored by a template
    assert (
        design["facts"]["stage_count"] == 0
        and ["line", "Rescue Line"] in design["facts"]["league_choices"]
    )
    for shown in (design, preview):
        assert shown["bundle"]["map"] is None and shown["bundle"]["screen"]["blocks"]
        assert shown["choices"] == [] and shown["checks"] == [] and shown["todos"]["count"] == 0


def test_a_review_list_too_short_for_the_template_sample_blocks_the_save(admin_client):
    row = row_of()
    body = save_body(row)
    tile(body["layout"], "f:rv_list", page="review").update(w=4, h=5)

    refused = post_json(admin_client, row, body)

    assert refused.status_code == 400 and "Too tall for the sample route" in refused.json()["error"]


def test_saving_stores_the_layout_its_hash_and_the_facts_and_a_moved_tile_comes_back(admin_client):
    row = row_of()
    body = save_body(row, facts={"name": "Line, our way", "notes": "Edited", "year": 2027})
    tile(body["layout"], "f:sc_clock", "phone").update(w=6)  # narrower: a different fit
    body["layout"]["blocks"][0]["label"] = "Changed on purpose"

    response = post_json(admin_client, row, body)

    row.refresh_from_db()
    assert response.status_code == 200, response.json()
    assert response.json()["cleared"] == 0
    assert response.json()["facts"]["name"] == "Line, our way" and response.json()["tokens"] == {}
    assert (row.name, row.notes, row.year, row.variant) == ("Line, our way", "Edited", 2027, "")
    assert row.layout["blocks"][0]["label"] == "Changed on purpose"
    assert tile(row.layout, "f:sc_clock", "phone")["w"] == 6
    assert row.source_hash == screen.layout_hash(row.layout)
    reopened = page_context(row)["design"]["bundle"]["screen"]
    assert tile(reopened, "f:sc_clock", "phone")["w"] == 6


def test_a_templates_flows_are_saved_with_it(admin_client):
    row = row_of()
    body = save_body(row)
    body["layout"]["flows"]["sc_stretch"]["nodes"][3].update(do="back")  # Yes goes back, not on
    body["layout"]["flows"]["run"]["nodes"][0].update(over="once", until="sign")

    assert post_json(admin_client, row, body).status_code == 200

    row.refresh_from_db()
    assert row.layout["flows"]["sc_stretch"]["nodes"][3]["do"] == "back"
    assert row.layout["flows"]["run"]["nodes"][0]["over"] == "once"
    assert row.source_hash == screen.layout_hash(row.layout)


def test_a_templates_score_actions_are_not_edited_in_the_library_and_a_flow_problem_blocks_the_save(
    admin_client,
):
    row = row_of()
    body = save_body(row)
    body["layout"]["flows"]["sc_stretch"]["nodes"][4]["n"] = 4  # raise to 4, not 3
    refused = post_json(admin_client, row, body)
    assert (
        refused.status_code == 400
        and "Score actions belong to a rule set" in refused.json()["error"]
    )

    body = save_body(row)
    body["layout"]["flows"]["sc_stretch"]["nodes"][0].update(block="in_exit")  # a different answer
    assert post_json(admin_client, row, body).status_code == 400  # the same rule, read elsewhere

    body = save_body(row)
    flow = body["layout"]["flows"]["sc_stretch"]
    flow["nodes"][3]["x"] = 700  # moving a node is no change of score
    assert post_json(admin_client, row, body).status_code == 200

    body = save_body(row)
    body["layout"]["flows"]["run"]["nodes"][0]["until"] = "never"
    refused = post_json(admin_client, row, body)
    assert refused.status_code == 400 and "has no exit" in refused.json()["error"]
    body["action"] = "preview"
    assert any(
        "has no exit" in c["text"] for c in post_json(admin_client, row, body).json()["checks"]
    )


def test_links_in_a_templates_layout_are_cleared_and_counted(admin_client):
    row = row_of()
    layout = copy.deepcopy(row.layout)
    layout["blocks"][0]["link"] = {"input": "in_exit"}
    layout["blocks"][1]["origin"] = "stage"  # nothing in a template was added in a stage
    layout["chips"][0]["link"] = {"element_type": "ramp"}
    layout["clock"] = {"link": {"input": "time1"}}
    assert without_links(layout)[1] == 3

    answer = post_json(admin_client, row, save_body(row, layout=layout)).json()

    row.refresh_from_db()
    assert answer["cleared"] == 3
    assert all(b["link"] is None and "origin" not in b for b in row.layout["blocks"])
    assert all(c["link"] is None for c in row.layout["chips"]) and "clock" not in row.layout


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            lambda b: b["layout"]["layouts"]["scoring"]["land"].append(
                {"ref": "g:sc_last", "x": 0, "y": 0, "w": 4, "h": 4}
            ),
            "placed twice",
        ),
        (lambda b: tile(b["layout"], "f:sc_clock").update(x=0, y=0), "overlap"),
        (lambda b: b["layout"].update(version=4), "version 4"),
        (lambda b: b.update(layout="{not json"), "not in the judge screen format"),
        (lambda b: b.update(facts={"name": ""}), "required"),
        (lambda b: b.update(facts={"name": "Rescue Maze 2026"}), "already a template called"),
        (lambda b: b.update(facts={"name": "rescue maze 2027"}), "already a template called"),
        (lambda b: b.update(facts={"league_type": "soccer"}), "valid choice"),
        (lambda b: b.update(facts=["name"]), "malformed"),
        (lambda b: b.update(action="delete"), "could not be read"),
    ],
)
def test_a_layout_or_facts_the_site_refuses_is_a_400_and_stores_nothing(
    admin_client, change, problem
):
    row = row_of()
    body = save_body(row)
    change(body)
    before = row.layout

    response = post_json(admin_client, row, body)

    row.refresh_from_db()
    assert response.status_code == 400 and problem in response.json()["error"]
    assert row.layout == before and row.name == LINE
    if body["action"] == "save":
        assert post_json(admin_client, row, {**body, "action": "preview"}).status_code == 400


def test_a_request_that_is_not_a_json_object_is_a_400(admin_client):
    row = row_of()
    for raw in ("{not json", "[]", "7"):
        response = admin_client.post(data_url(row), raw, content_type="application/json")
        assert response.status_code == 400


def test_a_bundled_name_is_refused_for_a_new_or_renamed_template_but_kept_by_its_own_row(
    admin_client,
):
    row = row_of()
    admin_client.post(LIBRARY, {"action": "create", "name": "Mine", "league_type": "line"})
    mine = RescueJudgeScreenTemplate.objects.get(name="Mine")

    admin_client.post(LIBRARY, {"action": "create", "name": LINE.upper(), "league_type": "line"})
    refused = admin_client.post(LIBRARY, {"action": "create", "name": LINE, "league_type": "line"})
    renamed = post_json(admin_client, mine, save_body(mine, facts={"name": "Rescue Maze 2026"}))
    kept = post_json(admin_client, row, save_body(row, facts={"notes": "Still bundled"}))

    assert refused.status_code == 302
    assert RescueJudgeScreenTemplate.objects.filter(name__iexact=LINE).count() == 1
    assert renamed.status_code == 400
    mine.refresh_from_db()
    assert mine.name == "Mine"
    assert kept.status_code == 200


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


def test_save_as_a_copy_makes_a_library_row_from_the_draft_and_leaves_the_edited_one(admin_client):
    row = row_of()
    body = save_body(row, action="copy", name="  Line,  our copy ")
    body["layout"]["blocks"][0]["label"] = "Only in the copy"
    before = row.layout

    made = post_json(admin_client, row, body)

    assert made.status_code == 200, made.json()
    copy = RescueJudgeScreenTemplate.objects.get(name="Line, our copy")
    assert made.json()["url"] == edit_url(copy)
    assert copy.tournament is None and copy.league_type == row.league_type
    assert copy.layout["blocks"][0]["label"] == "Only in the copy"
    row.refresh_from_db()
    assert row.layout == before  # the edited template stays as it was saved
    again = post_json(admin_client, row, body)
    assert again.status_code == 400 and "already" in again.json()["error"]
    assert post_json(admin_client, row, {**body, "name": LINE}).status_code == 400


def test_a_tournaments_own_template_is_not_in_the_site_library_and_cannot_be_edited_there(
    admin_client,
):
    row_of()
    mine = RescueJudgeScreenTemplate.objects.create(
        tournament=_run_stage().league.tournament,
        name="Ours",
        league_type="line",
        year=2026,
        layout=screen.empty(),
    )

    assert "Ours" not in admin_client.get(LIBRARY).content.decode()
    assert admin_client.get(edit_url(mine)).status_code == 404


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


def test_the_library_says_when_the_bundled_templates_are_newer_than_its_rows(admin_client):
    page = lambda: admin_client.get(LIBRARY).content.decode()  # noqa: E731
    assert "Newer bundled templates available" not in page()  # the first visit loaded them

    row = RescueJudgeScreenTemplate.objects.get(name=LINE)
    row.layout = {**row.layout, "chips": []}  # an old or edited row
    row.save()
    html = page()
    assert "Newer bundled templates available" in html and LINE in html
    assert "judge screens of stages are never changed" in html

    RescueJudgeScreenTemplate.objects.get(
        name="Rescue Maze 2026"
    ).delete()  # a missing one counts too
    assert library.newer_bundled_templates() == [LINE, "Rescue Maze 2026"]

    admin_client.post(LIBRARY, {"action": "load"})
    assert library.newer_bundled_templates() == []
    assert "Newer bundled templates available" not in page()
