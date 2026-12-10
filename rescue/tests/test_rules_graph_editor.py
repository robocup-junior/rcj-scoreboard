"""The rule graph editor's page and its actions: check, pop-up forms, apply, connect, save, try."""

import copy
import json

import pytest
from django.urls import reverse

from rescue.models import RescueRun
from rescue.rules import library, preview
from rescue.rules.graph import model
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.models import RescueRuleSet, content_hash
from rescue.rules.service import rule_set_for
from rescue.tests.graph_builder import GraphBuilder, set_node
from rescue.tests.test_rules_service import _host_client, _scored_run
from rescue.tests.views_helpers import _run_stage, _staff

pytestmark = pytest.mark.django_db


def _url(stage, rule_set):
    return reverse(
        "rescue:rule_set_edit",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "rule_set": rule_set.pk,
        },
    )


def _post(client, url, graph, action, **extra):
    raw = graph if isinstance(graph, str) else json.dumps(graph)
    if action == "save" and "base_hash" not in extra:  # what the page's hidden field holds
        pk = int(url.rstrip("/").rsplit("/", 1)[1])
        extra["base_hash"] = content_hash(RescueRuleSet.objects.get(pk=pk).definition)
    return client.post(url, {"action": action, "graph": raw, **extra})


def _editor(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    return stage, rule_set, _url(stage, rule_set), copy.deepcopy(rule_set.definition)


def _small():
    b = GraphBuilder("line", "Small")
    b.add("five", "number", "Five", value="")
    b.add("rd", "round", "Whole")
    b.add("tiles", "list", "Tiles", fields=[{"key": "n", "label": "Tiles", "kind": "number"}])
    b.link("five.value", "rd.in")
    return b


def test_save_stores_a_valid_graph_and_refuses_an_invalid_one_with_the_problem_named(client):
    _stage, rule_set, url, graph = _editor(client)
    set_node(graph, "fx_5.out", value="9")
    resp = _post(client, url, graph, "save")
    assert resp.status_code == 302
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5.out")["settings"]["value"] == "9"
    page = client.get(url).content.decode()
    assert "Saved. Runs already scored keep the rules they were scored with." in page

    broken = copy.deepcopy(graph)
    broken["links"] = [
        link for link in broken["links"] if link["to"] != {"node": "final", "port": "score"}
    ]
    resp = _post(client, url, broken, "save")
    page = resp.content.decode()
    assert resp.status_code == 400
    assert "Not saved" in page and "“Final score” needs a link into “score”" in page
    assert 'data-rg-node="final"' in page
    rule_set.refresh_from_db()
    assert any(
        link["to"] == {"node": "final", "port": "score"} for link in rule_set.definition["links"]
    )


NOISE = {
    "format": "rcj-rule-graph",
    "version": 1,
    "league": "line",
    "nodes": [{"junk": i} for i in range(5000)],
    "links": [],
}


@pytest.mark.parametrize(
    "garbled",
    [
        "",
        "{",
        "[]",
        {"format": "rcj-rule-graph", "version": 9},
        {"format": "rcj-rule-graph", "version": 1, "nodes": "x", "links": []},
        {"format": "rcj-rule-graph", "version": 1, "nodes": [{"id": []}], "links": []},
        {"format": "rcj-rule-graph", "version": 1, "nodes": [{"id": "a", "type": 1}], "links": []},
        {
            "format": "rcj-rule-graph",
            "version": 1,
            "nodes": [],
            "links": [{"id": "l", "from": "a", "to": "b"}],
        },
        {
            "format": "rcj-rule-graph",
            "version": 1,
            "nodes": [],
            "links": [],
            "deep": json.loads("[" * 200 + "]" * 200),
        },
        NOISE,
    ],
    ids=[
        "empty",
        "brace",
        "list",
        "version",
        "nodes-string",
        "id-list",
        "type-int",
        "link-str",
        "deep",
        "noise",
    ],
)
def test_a_garbled_graph_is_a_400_with_a_sentence_and_nothing_is_stored(client, garbled):
    _stage, rule_set, url, _graph = _editor(client)
    stored = copy.deepcopy(rule_set.definition)
    for action in ("save", "try", "check", "node_form", "link_form", "apply", "connect"):
        resp = _post(client, url, garbled, action)
        assert resp.status_code == 400, action
        assert resp.content.strip(), action
    page = _post(client, url, garbled, "save").content.decode()
    assert "Not saved" in page and "<li>" in page
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


def test_check_returns_problems_ports_and_summaries_and_stores_nothing(client):
    _stage, rule_set, url, graph = _editor(client)
    stored = copy.deepcopy(rule_set.definition)
    model.node(graph, "in_gap")["binds"] = "line.exit"  # a tick field on a ticks node
    graph["links"] = [link for link in graph["links"] if link["id"] != "l38"]
    resp = _post(client, url, graph, "check")
    data = resp.json()
    assert resp.status_code == 200
    codes = {p["code"] for p in data["problems"]}
    assert "needs-input" in codes and "bind-cleared" in codes
    assert {q["id"] for q in data["ports"]["final"]} == {"score", "raw", "time"}
    assert data["ports"]["final"][0] == {
        "id": "score",
        "dir": "in",
        "type": "number",
        "label": "score",
        "min": 1,
        "max": 1,
        "shape": "",
    }
    tiles = {p["id"]: p for p in data["ports"]["in_stretches"]}
    assert tiles["tiles"]["shape"] == "row" and tiles["tiles"]["type"] == "number"
    assert tiles["lop"]["type"] == "number" and tiles["reached"]["type"] == "yesno"
    assert (
        data["summaries"]["pp_gap.each"] == "10" and data["summaries"]["pp_gap.out"] == "\u00d7 all"
    )
    assert "final" not in data["summaries"]
    assert "cleared" not in data
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


def test_node_form_shows_a_problem_under_its_field_and_lists_connect_targets(client):
    _stage, _rule_set, url, _ = _editor(client)
    graph = _small().graph
    resp = _post(client, url, graph, "node_form", node="five")
    page = resp.content.decode()
    assert resp.status_code == 200
    assert "data-graph-form" in page and 'data-field="value"' in page
    assert 'data-kind="decimal"' in page and 'inputmode="decimal"' in page
    # The number's missing value is shown under its own field.
    field = page.split('data-field="value"')[1].split("</div>")[0:3]
    assert any("needs a number" in part for part in field)
    # Connect to… lists what the output can reach: not what is wired already, not a yes / no input.
    assert (
        "Connect Number to…" in page and "“Final score” · score" in page and "final/score" in page
    )
    connect = page.split("Connect Number to…")[1]
    assert "rd/in" not in connect and "“Whole”" not in connect
    # Connections names the port's type word.
    assert "number" in page and "to “Whole” · number" in page
    # The Whole node shows the wire into it with the input's allowed range and its output's number.
    whole = _post(client, url, graph, "node_form", node="rd").content.decode()
    assert "1..1" in whole and "“Five”" in whole and "from “Five”" in whole


def test_a_list_nodes_ports_say_per_row_and_its_options_are_nested_rows(client):
    _stage, _rule_set, url, _ = _editor(client)
    b = _small()
    b.add(
        "pick",
        "list",
        "Pick",
        fields=[
            {
                "key": "zone",
                "label": "Put in",
                "kind": "choice",
                "options": [{"key": "green", "label": "Green"}],
            }
        ],
    )
    page = _post(client, url, b.graph, "node_form", node="pick").content.decode()
    assert page.count("per row") >= 1 and "Put in: Green" in page
    assert 'data-rows data-token="__i__"' in page and 'data-rows data-token="__j__"' in page
    assert (
        'name="fields-0-options-0-key"' in page and 'name="fields-__i__-options-__j__-key"' in page
    )
    assert 'value="green"' in page and 'data-show-field="kind"' in page.replace("&quot;", '"')
    tiles = _post(client, url, b.graph, "node_form", node="tiles").content.decode()
    assert "“Final score” · score" in tiles and 'data-field="fields"' in tiles
    b.add("sum_of", "add", "Adder")
    free = _post(client, url, b.graph, "node_form", node="sum_of").content.decode()
    assert "Connect to terms from…" in free and "“Tiles” · Tiles (per row)" in free


def test_link_form_names_the_ends_and_has_only_a_name(client):
    _stage, _rule_set, url, _ = _editor(client)
    page = _post(client, url, _small().graph, "link_form", link="l1").content.decode()
    assert 'data-field="label"' in page and 'data-field="cap"' not in page
    assert "“Five”" in page and "“Whole”" in page and "number" in page


@pytest.mark.parametrize(
    ("typed", "sentence"),
    [("x", "not a number"), ("1.1234567", "more than 6 decimals"), ("", "Enter a number")],
)
def test_apply_refuses_a_bad_number_at_its_field_and_stores_the_normalised_one(
    client, typed, sentence
):
    _stage, _rule_set, url, _ = _editor(client)
    b = _small()
    refused = _post(
        client,
        url,
        b.graph,
        "apply",
        node="five",
        values=json.dumps({"label": "Five", "value": typed}),
    ).json()
    assert refused["ok"] is False and list(refused["errors"]) == ["value"]
    assert sentence in refused["errors"]["value"]
    accepted = _post(
        client,
        url,
        b.graph,
        "apply",
        node="five",
        values=json.dumps({"label": "Boost", "value": "1.40"}),
    ).json()
    assert accepted["ok"] is True
    assert accepted["item"]["settings"]["value"] == "1.4"
    assert accepted["item"]["label"] == "Boost" and accepted["item"]["id"] == "five"
    for value in ("5", 5):  # a whole number stays "5"
        done = _post(
            client, url, b.graph, "apply", node="five", values=json.dumps({"value": value})
        ).json()
        assert done["item"]["settings"]["value"] == "5"


def test_apply_reads_a_compare_op_and_lookup_rows_and_refuses_an_empty_lookup(client):
    _stage, _rule_set, url, _ = _editor(client)
    b = _small()
    b.add("cmp", "compare", "Is it", op="gt")
    b.add("lk", "lookup", "Points", values=[5, 3])

    def apply(node, values):
        return _post(client, url, b.graph, "apply", node=node, values=json.dumps(values)).json()

    assert apply("cmp", {"op": "lte"})["item"]["settings"]["op"] == "lte"
    assert list(apply("cmp", {"op": "bigger"})["errors"]) == ["op"]
    added = apply("lk", {"values": [{"value": "5"}, {"value": "3"}, {"value": "1.50"}]})
    assert added["item"]["settings"]["values"] == [5, 3, "1.5"]
    removed = apply("lk", {"values": [{"value": "5"}]})
    assert removed["item"]["settings"]["values"] == [5]
    refused = apply("lk", {"values": []})
    assert refused["ok"] is False and "at least one" in refused["errors"]["values"]
    link = _post(client, url, b.graph, "apply", link="l1", values=json.dumps({"label": "x"})).json()
    assert link["ok"] and link["item"]["settings"] == {"label": "x"}


def test_connect_refuses_a_loop_with_the_reason(client):
    _stage, _rule_set, url, _ = _editor(client)
    b = GraphBuilder("line", "Loop")
    b.add("a", "add")
    b.add("b", "add")
    b.link("a.out", "b.terms")
    loop = _post(
        client,
        url,
        b.graph,
        "connect",
        from_node="b",
        from_port="out",
        to_node="a",
        to_port="terms",
    ).json()
    assert loop["ok"] is False and "loop" in loop["reason"]
    fine = _post(
        client,
        url,
        b.graph,
        "connect",
        from_node="b",
        from_port="out",
        to_node="final",
        to_port="score",
    ).json()
    assert fine == {"ok": True, "reason": ""}


def test_saving_a_save_after_only_moving_nodes_says_nothing_to_save(client):
    _stage, rule_set, url, graph = _editor(client)
    before = rule_set.current_version()
    for n in graph["nodes"]:
        n["pos"] = {"x": 3, "y": 4}
    resp = _post(client, url, graph, "save")
    assert resp.status_code == 302
    assert "Nothing to save: there are no changes." in client.get(url).content.decode()
    rule_set.refresh_from_db()
    assert rule_set.current_version() == before
    assert _post(client, url, rule_set.definition, "save").status_code == 302


def test_the_page_says_what_changed_and_keeps_the_draft_in_the_hidden_field(client):
    _stage, rule_set, url, graph = _editor(client)
    set_node(graph, "fx_5.out", value="9")
    model.node(graph, "pp_gap.out")["label"] = "Gap worth"
    model.node(graph, "pp_ramp.each")["settings"]["value"] = "11"
    model.node(graph, "pp_ramp.each")["label"] = "Ramp worth"
    page = _post(client, url, graph, "try", try_run="").content.decode()
    assert 'name="graph"' in page and "Not saved yet." in page
    assert "Renamed “Gap points” to “Gap worth”." in page
    assert "Changed value of “Showed up: 5” from 5 to 9." in page
    assert "Renamed “10 points each” to “Ramp worth”." in page
    assert "Changed value of “Ramp worth” from 10 to 11." in page
    assert (
        'id="rg-canvas"' in page and 'id="rg-palette"' in page and 'aria-label="Problems"' in page
    )
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5.out")["settings"]["value"] == "5"


def test_only_staff_who_configure_the_league_may_edit(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    url = _url(stage, rule_set)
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
    assert client.get(_url(stage, maze)).status_code == 404
    assert _post(client, _url(stage, maze), "{}", "check").status_code == 404


def test_try_it_scores_a_run_under_the_draft_and_stores_nothing(client):
    stage, rule_set, url, graph = _editor(client)
    run = _scored_run(stage)
    set_node(graph, "fx_5.out", value="9")
    resp = _post(client, url, graph, "try", try_run=str(run.pk))
    page = resp.content.decode()
    assert resp.status_code == 200
    assert f"Score with these changes: <strong>{run.score + 4}</strong>" in page
    assert f"Scored now: {run.score}" in page
    label = dict(preview.run_choices(rule_set))[str(run.pk)]
    assert label in page and f"#{run.pk}" not in label
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5.out")["settings"]["value"] == "5"
    assert RescueRun.objects.get(pk=run.pk).score == run.score
    # A made-up run is a blank run, not an error page.
    assert _post(client, url, graph, "try", try_run="abc").status_code == 200


def test_try_with_a_graph_that_cannot_score_says_so_and_scores_nothing(client):
    _stage, _rule_set, url, graph = _editor(client)
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != "rnd.out"]
    resp = _post(client, url, graph, "try", try_run="")
    assert resp.status_code == 400 and "Score with these changes" not in resp.content.decode()


def test_a_tournament_editor_shows_the_try_card_and_the_library_editor_does_not(
    client, django_user_model
):
    _stage, _rule_set, url, _ = _editor(client)
    assert "Try these changes" in client.get(url).content.decode()
    library.load_bundled()
    original = RescueRuleSet.objects.filter(tournament__isnull=True).first()
    admin = django_user_model.objects.create_superuser("root@example.com", "pw")
    client.force_login(admin)
    library_url = reverse("rescue_rules:library_edit", kwargs={"pk": original.pk})
    page = client.get(library_url).content.decode()
    assert "Try these changes" not in page and "Cancel" in page and 'name="graph"' in page
    assert _post(client, library_url, original.definition, "save").status_code == 302


def test_the_editor_trail_runs_through_the_stage_and_its_rules_page(client):
    stage, _rule_set, url, _ = _editor(client)
    resp = client.get(url)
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


def test_a_rule_set_in_the_old_format_opens_an_empty_graph_with_a_notice(client):
    _stage, rule_set, url, _ = _editor(client)
    rule_set.definition = {"schema": 1, "elements": [], "bonuses": [], "multipliers": []}
    rule_set.save()
    resp = client.get(url)
    page = resp.content.decode()
    assert resp.status_code == 200 and "old format" in page
    shown = json.loads(resp.context["graph_text"])
    assert [n["type"] for n in shown["nodes"]] == ["final"] and shown["league"] == "line"
    # Building something and saving replaces the old rules.
    b = GraphBuilder("line", "New")
    b.add("fx", "number", value="1")
    b.link("fx.value", "final.score")
    assert _post(client, url, b.graph, "save").status_code == 302
    rule_set.refresh_from_db()
    assert model.is_graph(rule_set.definition)


def test_a_graph_built_from_nothing_is_saved_through_the_editor_and_scored(client):
    _stage, rule_set, url, _ = _editor(client)
    b = GraphBuilder("line", "Plain")
    b.add("tk", "tick", "Showed up")
    b.add("c", "count", "Tiles", min=0)
    b.add("each", "number", "Each", value="2.50")
    b.add("zero", "number", "Nothing", value="0")
    b.add("times", "multiply", "Points")
    b.add("gate", "if", "Only if showed up")
    b.add("whole", "round", "Whole points")
    b.link("c.count", "times.factors")
    b.link("each.value", "times.factors")
    b.link("tk.value", "gate.condition")
    b.link("times.out", "gate.then")
    b.link("zero.value", "gate.else")
    b.link("gate.out", "whole.in")
    b.link("whole.out", "final.score")
    assert _post(client, url, b.graph, "check").json()["problems"] == [
        p for p in _post(client, url, b.graph, "check").json()["problems"] if p["level"] == "note"
    ]
    assert _post(client, url, b.graph, "save").status_code == 302
    rule_set.refresh_from_db()
    stored = rule_set.definition
    assert model.node(stored, "each")["settings"]["value"] == "2.50"  # stored as posted
    assert evaluate(stored, {"tk": True, "c": 3}).score == 8  # 7.5 rounds half up
    assert evaluate(stored, {"tk": True, "c": 4}).score == 10
    assert evaluate(stored, {"tk": False, "c": 4}).score == 0
    assert _post(client, url, stored, "check").json()["summaries"]["each"] == "2.5"
