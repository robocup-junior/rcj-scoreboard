"""The rule-set editor: one form, one Save. Reading a post back, the draft (Add / Remove / arrows
change the page, not the stored rules), problems shown next to their field, Try it."""

import json

import pytest
from django.urls import reverse

from rescue.rules import editor, editor_page, library, preview
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import rule_set_for
from rescue.tests.test_rules_service import _host_client, _scored_run
from rescue.tests.views_helpers import _run_stage, _staff

pytestmark = pytest.mark.django_db


def _fields(definition, league_type):
    """What a browser posts for an untouched editor page: every field of every card."""
    built = editor_page.build(definition, league_type)
    post = {"draft": json.dumps(definition)}
    for tab in built["tabs"]:
        groups = [g for s in tab["sections"] for c in s["cards"] for g in c["groups"]]
        groups += tab["final"]["groups"] if tab["final"] else []
        for step in tab["final"]["formula"]["steps"] if tab["final"] else []:
            for item in step["items"]:
                post[f"final-0-{item['seen']}"] = "1"
                if item["counts"]:
                    post[f"final-0-{item['name']}"] = "1"
        for group in groups:
            for f in group["fields"]:
                if f["kind"] == "rows":
                    for row in f["rows"]:
                        for cell in row["cells"]:
                            if cell["value"] != "":
                                post[cell["name"]] = str(cell["value"])
                elif f["kind"] == "check":
                    if f["value"]:
                        post[f["name"]] = "1"
                elif f["value"] is not None and f["value"] != "":
                    post[f["name"]] = str(f["value"])
    return post


def _editor_url(stage, rule_set):
    return reverse(
        "rescue:rule_set_edit",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "rule_set": rule_set.pk,
        },
    )


def _bundled():
    return json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]


@pytest.mark.parametrize("entry", _bundled(), ids=lambda e: e["name"])
def test_saving_an_untouched_editor_page_changes_no_rule_of_any_bundled_rule_set(entry):
    definition, league = entry["definition"], entry["league_type"]
    draft, errors = editor.read_draft(definition, _fields(definition, league), league)
    assert errors == {}
    assert draft == definition


def test_the_editor_saves_an_element_and_a_multiplier_as_whole_thousandths(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    post = _fields(rule_set.definition, "line")
    gap = next(i for i, e in enumerate(rule_set.definition["elements"]) if e["key"] == "gap")
    post[f"elements-{gap}-group"] = "Hazards"
    post[f"elements-{gap}-points_kind"] = "fixed"
    post[f"elements-{gap}-points_fixed"] = "12"
    post["multipliers-0-factor"] = "1.5"
    post["multipliers-0-floor"] = "1.25"
    post["multipliers-0-minus"] = "0,05"
    resp = client.post(_editor_url(stage, rule_set), post)
    assert resp.status_code == 302
    rule_set.refresh_from_db()
    assert rule_set.definition["elements"][gap]["points"] == 12
    assert rule_set.definition["elements"][gap]["group"] == "Hazards"
    po = rule_set.definition["multipliers"][0]["per_occurrence"]
    assert (po["factor_milli"], po["floor_milli"], po["minus_per_counter"]["milli"]) == (
        1500,
        1250,
        50,
    )


def test_more_than_three_decimals_is_refused_at_its_field_and_nothing_is_stored(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    before = json.dumps(rule_set.definition, sort_keys=True)
    _host_client(client, stage.league.tournament)
    post = _fields(rule_set.definition, "line")
    post["multipliers-0-factor"] = "1.2345"
    resp = client.post(_editor_url(stage, rule_set), post)
    page = resp.content.decode()
    assert resp.status_code == 400
    assert "more than 3 decimals" in page
    assert 'id="multipliers-0-factor"' in page and "is-invalid" in page
    assert 'value="1.2345"' in page  # what was typed is still there
    assert "data-tab-multipliers" in page
    assert (
        'data-tab-multipliers data-rule-panel="multipliers">' in page
    )  # the tab with the problem is the shown one
    rule_set.refresh_from_db()
    assert json.dumps(rule_set.definition, sort_keys=True) == before


def test_add_and_remove_change_the_page_only_and_save_stores_them_together(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    url = _editor_url(stage, rule_set)
    count = len(rule_set.definition["elements"])
    post = {**_fields(rule_set.definition, "line"), "action": "add:elements"}
    resp = client.post(url, post)
    assert resp.status_code == 200 and "New scoring element" in resp.content.decode()
    rule_set.refresh_from_db()
    assert len(rule_set.definition["elements"]) == count  # nothing stored yet
    draft = json.loads(resp.context["draft_json"])
    assert len(draft["elements"]) == count + 1
    # Remove the first element on the draft the page carries, then Save: both land at once.
    removed = draft["elements"][0]["key"]
    post = {**_fields(draft, "line"), "action": "remove:elements:0"}
    draft_two = json.loads(client.post(url, post).context["draft_json"])
    assert len(draft_two["elements"]) == count
    resp = client.post(url, {**_fields(draft_two, "line"), "action": "save"})
    assert resp.status_code == 302
    rule_set.refresh_from_db()
    keys = [e["key"] for e in rule_set.definition["elements"]]
    assert removed not in keys and "new_scoring_element" in keys


def test_the_arrows_move_an_item_in_the_draft(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    first, second = (e["key"] for e in rule_set.definition["elements"][:2])
    post = {**_fields(rule_set.definition, "line"), "action": "down:elements:0"}
    draft = json.loads(client.post(_editor_url(stage, rule_set), post).context["draft_json"])
    assert [e["key"] for e in draft["elements"][:2]] == [second, first]
    rule_set.refresh_from_db()
    assert rule_set.definition["elements"][0]["key"] == first


def test_a_counter_in_use_cannot_be_removed_and_an_unused_one_can():
    definition = rule_set_for(_run_stage()).definition
    with pytest.raises(editor.CardError, match="used by") as caught:
        editor.act(editor.deepcopy(definition), "remove:counters:0")
    assert caught.value.at == ("counters", 0)
    draft = editor.deepcopy(definition)
    editor.act(draft, "add:counters")
    last = len(draft["counters"]) - 1
    assert draft["counters"][last]["label"] == "New counter"
    editor.act(draft, f"remove:counters:{last}")
    assert draft == definition


def test_a_new_maze_element_is_set_up_from_pick_lists_and_rows_alone():
    definition = rule_set_for(_run_stage(stage_type="maze")).definition
    draft = editor.deepcopy(definition)
    editor.act(draft, "add:elements")
    i = len(draft["elements"]) - 1
    p = f"elements-{i}-"
    post = {
        **_fields(draft, "maze"),
        f"{p}label": "Bonus victim", f"{p}source": "map_items:victim", f"{p}judge": "check",
        f"{p}points_kind": "by_attribute", f"{p}max_total": "4",
        f"{p}cat_0_a": "letter", f"{p}cat_0_b": "linear", f"{p}cat_0_v": "1",
        f"{p}cat_1_a": "other", f"{p}cat_1_b": "floating", f"{p}cat_1_v": "4",
        f"{p}mul_0_cat": "tile_class|floating", f"{p}mul_0_factor": "1.5",
        f"{p}cond_0_kind": "counter:lop", f"{p}cond_0_n": "2", f"{p}cond_1_kind": "input:exit",
    }  # fmt: skip
    read, errors = editor.read_draft(definition, post, "maze")
    assert errors == {}
    new = read["elements"][i]
    assert new["points"] == {
        "by_attribute": ["victim_class", "tile_class"],
        "table": {"letter|linear": 1, "other|floating": 4},
    }
    assert new["multiply_by_attribute"] == {"attribute": "tile_class", "table": {"floating": 1500}}
    assert {"input": "exit"} in new["requires"]
    assert {"counter_at_least": {"of": "lop", "value": 2}} in new["requires"]
    assert editor.problems(read) == ({}, [])


def test_a_problem_with_the_rules_is_shown_at_its_field_and_nothing_is_stored(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    post = _fields(rule_set.definition, "line")
    gap = next(i for i, e in enumerate(rule_set.definition["elements"]) if e["key"] == "gap")
    post[f"elements-{gap}-points_kind"] = "per_tile_by_attempt"
    post[f"elements-{gap}-tile_0_v"] = "5"  # no counter chosen to count the attempts by
    resp = client.post(_editor_url(stage, rule_set), post)
    page = resp.content.decode()
    assert resp.status_code == 400
    assert "choose the counter the attempts are counted by" in page
    assert "invalid-feedback" in page
    assert "Scoring elements · 1 to fix" in page
    rule_set.refresh_from_db()
    assert rule_set.definition["elements"][gap]["points"] == 10


def test_only_staff_who_configure_the_league_may_edit(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    url = _editor_url(stage, rule_set)
    client.force_login(_staff(stage.league.tournament, "rescue.judge"))
    assert client.get(url).status_code == 403
    client.force_login(_staff(stage.league.tournament, "soccer.committee"))
    assert client.post(url, {"action": "save"}).status_code == 403


def test_a_copy_of_another_leagues_rules_cannot_be_opened_from_this_stage(client):
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    maze = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Maze 2026")], tournament
    )[0]
    _host_client(client, tournament)
    assert client.get(_editor_url(stage, maze)).status_code == 404


def test_try_it_scores_a_run_under_the_changes_on_the_page_and_stores_nothing(client):
    stage = _run_stage()
    run = _scored_run(stage)
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    post = {**_fields(rule_set.definition, "line"), "action": "try", "try_run": str(run.pk)}
    showed_up = next(
        i for i, b in enumerate(rule_set.definition["bonuses"]) if b["key"] == "showed_up"
    )
    post[f"bonuses-{showed_up}-constant"] = "50"
    resp = client.post(_editor_url(stage, rule_set), post)
    page = resp.content.decode()
    assert resp.status_code == 200
    assert "Score with these changes: <strong>70</strong>" in page  # 20 points of tiles + 50
    assert "Scored now: 25" in page
    label = dict(preview.run_choices(rule_set))[str(run.pk)]
    assert label in page and f"#{run.pk}" not in label  # runs are named, not numbered
    rule_set.refresh_from_db()
    assert rule_set.definition["bonuses"][showed_up]["constant"] == 5


def test_a_tournament_editor_shows_the_try_card_and_the_library_editor_does_not(
    client, django_user_model
):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    assert "Try these changes" in client.get(_editor_url(stage, rule_set)).content.decode()
    library.load_bundled()
    original = RescueRuleSet.objects.filter(tournament__isnull=True).first()
    admin = django_user_model.objects.create_superuser("root@example.com", "pw")
    client.force_login(admin)
    page = client.get(
        reverse("rescue_rules:library_edit", kwargs={"pk": original.pk})
    ).content.decode()
    assert "Try these changes" not in page and "Cancel" in page


def test_the_editor_trail_runs_through_the_stage_and_its_rules_page(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    resp = client.get(_editor_url(stage, rule_set))
    page = resp.content.decode()
    rules = reverse(
        "rescue:stage_rules",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )
    assert [c.label for c in resp.context["nav_crumbs"]][-2:] == [stage.league.abbrev, stage.name]
    assert f'<a href="{rules}">Rules</a>' in page


def test_a_refused_table_cell_keeps_what_was_typed_in_it(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    post = _fields(rule_set.definition, "line")
    post["bonuses-0-term_0_times"] = "1.5"
    resp = client.post(_editor_url(stage, rule_set), post)
    page = resp.content.decode()
    assert resp.status_code == 400 and "Times must be whole numbers." in page
    assert 'name="bonuses-0-term_0_times" value="1.5"' in page


def test_a_removal_survives_a_refused_save_and_the_fix_lands_on_the_right_items(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    url = _editor_url(stage, rule_set)
    elements = rule_set.definition["elements"]
    removed, kept = elements[0]["key"], elements[1]["key"]
    post = {**_fields(rule_set.definition, "line"), "action": "remove:elements:0"}
    draft = json.loads(client.post(url, post).context["draft_json"])
    # A problem in the kept element: a points table that skips 2.
    first = "elements-0-"
    post = {
        **_fields(draft, "line"),
        f"{first}points_kind": "by_quantity",
        f"{first}qty_0_k": "1", f"{first}qty_0_v": "5",
        f"{first}qty_1_k": "3", f"{first}qty_1_v": "9",
    }  # fmt: skip
    resp = client.post(url, post)
    assert resp.status_code == 400
    carried = json.loads(resp.context["draft_json"])
    assert [e["key"] for e in carried["elements"]] == [e["key"] for e in draft["elements"]]
    # Fix it and save the page as it now stands: the removal is stored and the table landed on
    # the element it was typed for, not on its neighbour.
    post = {**_fields(carried, "line"), f"{first}qty_1_k": "2"}
    assert client.post(url, post).status_code == 302
    rule_set.refresh_from_db()
    saved = rule_set.definition["elements"]
    assert removed not in [e["key"] for e in saved]
    assert saved[0]["key"] == kept and saved[0]["points"] == {"by_quantity": {"1": 5, "2": 9}}


def test_a_removal_says_it_is_not_saved_and_can_be_put_back(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    url = _editor_url(stage, rule_set)
    first = rule_set.definition["elements"][0]
    post = {**_fields(rule_set.definition, "line"), "action": "remove:elements:0"}
    resp = client.post(url, post)
    page = resp.content.decode()
    assert "Not saved yet." in page and "1 scoring element removed" in page
    assert f"Put back {first['label']}" in page
    draft = json.loads(resp.context["draft_json"])
    post = {**_fields(draft, "line"), "action": f"restore:elements:{first['key']}"}
    back = client.post(url, post)
    restored = json.loads(back.context["draft_json"])
    assert restored["elements"] == rule_set.definition["elements"]
    assert "Not saved yet." not in back.content.decode()


def test_a_refused_removal_is_a_note_not_a_problem_and_not_unsaved(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    post = {**_fields(rule_set.definition, "line"), "action": "remove:counters:0"}
    resp = client.post(_editor_url(stage, rule_set), post)
    page = resp.content.decode()
    assert resp.status_code == 200 and "is used by" in page
    assert "to fix" not in page and "Needs fixing" not in page
    assert resp.context["is_draft"] is False


def test_saving_nothing_says_so_and_a_problem_names_its_card(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    url = _editor_url(stage, rule_set)
    resp = client.post(url, _fields(rule_set.definition, "line"), follow=True)
    assert "Nothing to save" in resp.content.decode()
    post = _fields(rule_set.definition, "line")
    post["bonuses-0-times"] = "x"
    post["bonuses-0-term_0_times"] = "1.5"
    page = client.post(url, post).content.decode()
    title = rule_set.definition["bonuses"][0]["label"]
    assert f"{title}: times must be whole numbers." in page


def test_summaries_read_as_sentences():
    definition = rule_set_for(_run_stage(stage_type="maze")).definition
    bonus = editor_page.bonus_summary(definition["bonuses"][0], definition)
    assert " + -" not in bonus and " - " in bonus
    deduction = definition["deductions"][0]
    card = editor_page.build(definition, "maze")["tabs"][3]["sections"][0]["cards"][0]
    assert card["summary"] == f"{deduction['label']}: {deduction['points']} points each"


def test_an_any_of_condition_is_a_row_that_can_be_removed():
    definition = rule_set_for(_run_stage()).definition
    index = next(i for i, b in enumerate(definition["bonuses"]) if b["key"] == "showed_up")
    post = _fields(definition, "line")
    row = post[f"bonuses-{index}-cond_0_kind"]
    assert row == "keep:0"
    kept, errors = editor.read_draft(definition, post, "line")
    assert errors == {} and kept["bonuses"][index]["when"] == definition["bonuses"][index]["when"]
    page = editor_page.build(definition, "line")
    words = [
        label
        for tab in page["tabs"]
        for s in tab["sections"]
        for card in s["cards"]
        for g in card["groups"]
        for f in g["fields"]
        if f["name"] == f"bonuses-{index}-cond"
        for r in f["rows"][:1]
        for _v, label in r["cells"][0]["choices"][-1:]
    ]
    assert words == ["Any of: Showed up is on, or The score so far is above 0"]
    del post[f"bonuses-{index}-cond_0_kind"]
    removed, _ = editor.read_draft(definition, post, "line")
    assert removed["bonuses"][index]["when"] == []


def test_a_deduction_has_no_floor_and_the_final_score_says_never_below_zero():
    definition = rule_set_for(_run_stage(stage_type="maze")).definition
    assert definition["final"]["min"] == 0
    page = editor_page.build(definition, "maze")
    names = [
        f["name"]
        for tab in page["tabs"]
        for s in tab["sections"]
        for c in s["cards"]
        for g in c["groups"]
        for f in g["fields"]
        if c["section"] == "deductions"
    ]
    assert names and not any(n.endswith("-floor") for n in names)
    assert "Never below 0" in page["tabs"][-1]["final"]["summary"]


def _maze():
    return rule_set_for(_run_stage(stage_type="maze")).definition


def test_a_map_item_in_use_cannot_be_removed_and_the_message_names_what_uses_it():
    draft = editor.deepcopy(_maze())
    victim = next(i for i, t in enumerate(draft["map_items"]) if t["key"] == "victim")
    with pytest.raises(editor.CardError, match="Victim is used by Victim") as caught:
        editor.act(draft, f"remove:map_items:{victim}")
    assert caught.value.at == ("map_items", victim)
    editor.act(draft, "add:map_items")
    last = len(draft["map_items"]) - 1
    editor.act(draft, f"remove:map_items:{last}")
    assert draft == _maze()


def test_an_element_comes_from_a_map_item_picked_by_its_label_and_a_new_type_is_offered():
    draft = editor.deepcopy(_maze())
    editor.act(draft, "add:map_items")
    page = editor_page.build(draft, "maze")
    elements = next(t for t in page["tabs"] if t["key"] == "elements")
    source = next(
        f
        for g in elements["sections"][0]["cards"][0]["groups"]
        for f in g["fields"]
        if f["name"].endswith("-source")
    )
    labels = [label for _value, label in source["choices"]]
    assert "Victim on the map" in labels and "New map item on the map" in labels
    assert not any("map_items:" in label for label in labels)


def test_a_map_items_attributes_are_edited_as_rows_and_a_rename_keeps_the_key():
    definition = _maze()
    victim = next(i for i, t in enumerate(definition["map_items"]) if t["key"] == "victim")
    p = f"map_items-{victim}-"
    post = _fields(definition, "maze")
    assert post[f"{p}attr_0_akey"] == "victim_class"
    for n in (0, 1):  # the two rows of "Victim type", renamed
        post[f"{p}attr_{n}_name"] = "Kind of victim"
    post[f"{p}attr_9_name"] = "Weight"
    post[f"{p}attr_9_set_by"] = "map"
    draft, errors = editor.read_draft(definition, post, "maze")
    assert errors == {}
    attrs = {a["key"]: a for a in draft["map_items"][victim]["attributes"]}
    assert attrs["victim_class"]["label"] == "Kind of victim"
    assert [v["key"] for v in attrs["victim_class"]["values"]] == ["letter", "other"]
    assert attrs["weight"] == {"key": "weight", "label": "Weight", "set_by": "map", "number": True}
    assert editor.problems(draft) == ({}, [])
    for n in (0, 1):  # take the attribute out: the victim's table by type has nothing to read
        for cell in ("name", "value", "set_by", "akey", "vkey"):
            post.pop(f"{p}attr_{n}_{cell}", None)
    draft, _ = editor.read_draft(definition, post, "maze")
    problems, _ = editor.problems(draft)
    assert any("no attribute" in text for found in problems.values() for text in found.values())


def test_the_rescue_kit_is_a_judge_count_under_each_scored_victim_and_not_a_map_item():
    definition = _maze()
    assert "rescue_kit" not in [t["key"] for t in definition["map_items"]]
    kit = next(e for e in definition["elements"] if e["key"] == "rescue_kit")
    assert kit["source"] == {"children_of": "victim"} and kit["judge"] == "count"
    assert kit["max_per_instance"] == {"by_attribute": "kits_allowed"}
    page = editor_page.build(definition, "maze")
    note = next(
        c["note"]
        for t in page["tabs"]
        for s in t["sections"]
        for c in s["cards"]
        if c["title"] == "Rescue kit"
    )
    assert note == (
        "Recorded by the judge for each scored victim: Rescue kit, how many, "
        "at most as many as its rescue kits allowed, at most 8 in a run"
    )
