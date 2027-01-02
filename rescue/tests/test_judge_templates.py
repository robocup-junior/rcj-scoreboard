"""The site library of judge screen templates: what a site admin may save, copy and delete."""

import copy
import json

import pytest
from django.db.models import QuerySet
from django.urls import reverse

from rescue.judge import screen
from rescue.judge.models import RescueJudgeScreen, RescueJudgeScreenTemplate
from rescue.rules import library
from rescue.rules.service import rule_set_for
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db

LIBRARY = reverse("rescue_judge_templates:library")
LINE = "Rescue Line 2027"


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
    tokens = {"template": row.updated_at.isoformat()}
    return {"action": "save", "layout": copy.deepcopy(row.layout), "tokens": tokens, **changes}


def page_context(row):
    """What the designer page is given (the view's context; the markup is the designer template's)."""
    from django.test import RequestFactory

    from rescue.judge.template_views import LibraryEditView

    view = LibraryEditView()
    view.setup(RequestFactory().get(edit_url(row)), pk=row.pk)
    return view.get_context_data()


def tile(layout, ref, device="land", page="scoring"):
    return next(t for t in layout["layouts"][page][device] if t["ref"] == ref)


def test_the_library_loads_the_bundled_templates_and_says_when_they_are_newer(
    admin_client, monkeypatch
):
    assert not RescueJudgeScreenTemplate.objects.exists()

    html = admin_client.get(LIBRARY).content.decode()

    assert set(RescueJudgeScreenTemplate.objects.values_list("name", flat=True)) == set(
        library.bundled_template_names()
    )
    assert LINE in html

    page = lambda: admin_client.get(LIBRARY).content.decode()  # noqa: E731
    assert "Newer bundled templates available" not in page()  # the first visit loaded them

    row = RescueJudgeScreenTemplate.objects.get(name=LINE)
    first, *rest = row.layout["blocks"]
    row.layout = {**row.layout, "blocks": [{**first, "label": "Edited"}, *rest]}  # an edited row
    row.save()
    html = page()
    assert "Newer bundled templates available" in html and LINE in html
    assert "judge screens of stages are never changed" in html

    RescueJudgeScreenTemplate.objects.get(
        name="Rescue Maze 2027"
    ).delete()  # a missing one counts too
    assert library.newer_bundled_templates() == [LINE, "Rescue Maze 2027"]

    admin_client.post(LIBRARY, {"action": "load"})
    assert library.newer_bundled_templates() == []
    assert "Newer bundled templates available" not in page()

    # loading again changes nothing, never touches an admin's row, and a bundled row is the file's
    assert library.load_bundled_templates() == 0
    mine = RescueJudgeScreenTemplate.objects.create(
        name="Our own", league_type="line", year=2026, layout=screen.empty()
    )
    assert library.load_bundled_templates() == 0
    mine.refresh_from_db()
    assert mine.layout == screen.empty()
    edited = RescueJudgeScreenTemplate.objects.get(name="Rescue Maze 2027")
    edited.notes = "changed"
    edited.save()
    assert library.load_bundled_templates() == 1

    # the template of a rule set: a missing bundled one is loaded and preferred to an admin's
    rule_set = rule_set_for(_run_stage())
    RescueJudgeScreenTemplate.objects.filter(name=LINE).delete()
    mine = RescueJudgeScreenTemplate.objects.create(
        name="Ours for the rules",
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

    # an older year takes the bundled screen of its league
    RescueJudgeScreenTemplate.objects.filter(tournament=None).exclude(
        name__in=library.bundled_template_names()
    ).delete()
    library.load_bundled()
    old = library.library_rows().get(name=LINE)
    old.year = 2026  # a copy made before the bundle moved to 2027
    assert library.template_for(old).name == LINE

    # another creator's row landing between the lookup and the insert is not an error
    # the lookup runs before the other creator's row lands: it finds nothing, the insert collides
    monkeypatch.setattr(QuerySet, "first", lambda self: None)
    assert library.load_bundled_templates(only=LINE) == 0
    assert RescueJudgeScreenTemplate.objects.filter(name=LINE).count() == 1


def test_the_designer_gets_every_bundled_template_and_a_save_stores_it_without_links(admin_client):
    for name in library.bundled_template_names():
        row = row_of(name)

        page = page_context(row)
        design = page["design"]
        preview = post_json(admin_client, row, {**save_body(row), "action": "preview"}).json()

        assert page["template"] == row and page["rule_set"] is not None
        assert design["mode"] == "library" and design["facts"]["name"] == name
        assert (
            design["facts"]["stage_count"] == 0
            and ["line", "Rescue Line"] in design["facts"]["league_choices"]
        )
        for shown in (design, preview):
            assert shown["bundle"]["map"] is None and shown["bundle"]["screen"]["blocks"]
            assert shown["choices"] == []
            # a Note only: the Review list of a long route is shown smaller
            assert [c for c in shown["checks"] if c["level"] != "note"] == []

    # Save stores the layout, its hash and the facts
    row = row_of()
    body = save_body(row, facts={"name": "Line, our way", "notes": "Edited", "year": 2027})
    tile(body["layout"], "f:sc_clock", "phone").update(w=300)  # narrower: a different fit
    body["layout"]["blocks"][0]["label"] = "Changed on purpose"

    response = post_json(admin_client, row, body)

    row.refresh_from_db()
    assert response.status_code == 200, response.json()
    assert response.json()["cleared"] == 0
    assert response.json()["facts"]["name"] == "Line, our way"
    saved = response.json()["tokens"]
    assert post_json(admin_client, row, body).status_code == 409  # another admin's older page
    assert post_json(admin_client, row, {**body, "tokens": saved}).status_code == 200
    assert (row.name, row.notes, row.year, row.variant) == ("Line, our way", "Edited", 2027, "")
    assert row.layout["blocks"][0]["label"] == "Changed on purpose"
    assert tile(row.layout, "f:sc_clock", "phone")["w"] == 300
    assert row.source_hash == screen.layout_hash(row.layout)
    reopened = page_context(row)["design"]["bundle"]["screen"]
    assert tile(reopened, "f:sc_clock", "phone")["w"] == 300

    # links in a template's layout are cleared and counted
    row.refresh_from_db()
    layout = copy.deepcopy(row.layout)
    layout["blocks"][0]["link"] = {"input": "in_exit"}
    layout["blocks"][1]["origin"] = "stage"  # nothing in a template was added in a stage
    layout["clock"] = {"link": {"input": "time1"}}

    answer = post_json(admin_client, row, save_body(row, layout=layout)).json()

    row.refresh_from_db()
    assert answer["cleared"] == 2
    assert all(b["link"] is None and "origin" not in b for b in row.layout["blocks"])
    assert "clock" not in row.layout


@pytest.mark.usefixtures("loop_screens")
def test_a_templates_flows_are_saved_but_its_score_actions_are_not_edited_there(admin_client):
    row = row_of()
    body = save_body(row)
    body["layout"]["flows"]["sc_stretch"]["nodes"][3].update(do="back")  # Yes goes back, not on
    stuck = json.loads(json.dumps(body))
    stuck["layout"]["flows"]["run"]["nodes"][0].update(until="never")  # a Must fix
    assert "has no exit" in post_json(admin_client, row, stuck).json()["error"]
    body["layout"]["flows"]["run"]["nodes"][0].update(over="once", until="sign")

    assert post_json(admin_client, row, body).status_code == 200

    row.refresh_from_db()
    assert row.layout["flows"]["sc_stretch"]["nodes"][3]["do"] == "back"
    assert row.layout["flows"]["run"]["nodes"][0]["over"] == "once"
    assert row.source_hash == screen.layout_hash(row.layout)

    # score actions belong to a rule set
    row.refresh_from_db()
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


def test_what_the_site_library_refuses(admin_client):
    row = row_of()
    refusals = [
        (lambda b: b.update(layout="{not json"), "not in the judge screen format"),
        (lambda b: b.update(facts={"name": ""}), "required"),
        (lambda b: b.update(facts={"name": "rescue maze 2027"}), "already a template called"),
        (lambda b: b.update(facts={"league_type": "soccer"}), "valid choice"),
        (lambda b: b.update(facts=["name"]), "malformed"),
        (lambda b: b.update(action="delete"), "could not be read"),
    ]
    before = row.layout
    for change, problem in refusals:
        body = save_body(row)
        change(body)
        response = post_json(admin_client, row, body)
        row.refresh_from_db()
        assert response.status_code == 400 and problem in response.json()["error"], problem
        assert row.layout == before and row.name == LINE
        if body["action"] == "save":
            assert post_json(admin_client, row, {**body, "action": "preview"}).status_code == 400
    for raw in ("{not json", "[]", "7"):
        response = admin_client.post(data_url(row), raw, content_type="application/json")
        assert response.status_code == 400

    # a bundled name is refused for a new or renamed template but kept by its own row
    admin_client.post(LIBRARY, {"action": "create", "name": "Mine", "league_type": "line"})
    mine = RescueJudgeScreenTemplate.objects.get(name="Mine")

    admin_client.post(LIBRARY, {"action": "create", "name": LINE.upper(), "league_type": "line"})
    refused = admin_client.post(LIBRARY, {"action": "create", "name": LINE, "league_type": "line"})
    renamed = post_json(admin_client, mine, save_body(mine, facts={"name": "Rescue Maze 2027"}))
    kept = post_json(admin_client, row, save_body(row, facts={"notes": "Still bundled"}))

    assert refused.status_code == 302
    assert RescueJudgeScreenTemplate.objects.filter(name__iexact=LINE).count() == 1
    assert renamed.status_code == 400
    mine.refresh_from_db()
    assert mine.name == "Mine"
    assert kept.status_code == 200

    # a tournament's own template is not in the site library
    mine = RescueJudgeScreenTemplate.objects.create(
        tournament=_run_stage().league.tournament,
        name="Ours",
        league_type="line",
        year=2026,
        layout=screen.empty(),
    )

    assert "Ours" not in admin_client.get(LIBRARY).content.decode()
    assert admin_client.get(edit_url(mine)).status_code == 404


def test_a_template_is_copied_saved_as_a_copy_and_deleted(admin_client):
    row = row_of()

    admin_client.post(reverse("rescue_judge_templates:library_copy", kwargs={"pk": row.pk}))
    admin_client.post(reverse("rescue_judge_templates:library_copy", kwargs={"pk": row.pk}))

    copies = RescueJudgeScreenTemplate.objects.filter(name__startswith="Copy of")
    assert sorted(c.name for c in copies) == [f"Copy of {LINE}", f"Copy of {LINE} (2)"]
    assert all(c.layout == row.layout and c.source_hash == row.source_hash for c in copies)

    row.refresh_from_db()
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

    # deleting a template leaves the stages that copied it their screens
    stage = _run_stage()
    mine = RescueJudgeScreen.objects.create(stage=stage, layout=row.layout, template=row)

    admin_client.post(LIBRARY, {"action": "delete", "template": row.pk})

    mine.refresh_from_db()
    assert not RescueJudgeScreenTemplate.objects.filter(pk=row.pk).exists()
    assert mine.template is None and mine.layout == row.layout
