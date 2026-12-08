"""The rule graph editor's page and its actions: check, pop-up forms, apply, connect, save, try."""

import copy
import json

import pytest
from django.urls import reverse

from rescue.models import RescueRun
from rescue.rules import library, preview
from rescue.rules.graph import model
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.models import RescueRuleSet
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
    return client.post(url, {"action": action, "graph": raw, **extra})


def _editor(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    _host_client(client, stage.league.tournament)
    return stage, rule_set, _url(stage, rule_set), copy.deepcopy(rule_set.definition)


def _small():
    b = GraphBuilder("line", "Small")
    b.add("fx", "fixed", "Five", points=5)
    b.add("fl", "floor", "Not below", value=None)
    b.link("fx.points", "fl.in")
    return b


def test_save_stores_a_valid_graph_and_refuses_an_invalid_one_with_the_problem_named(client):
    _stage, rule_set, url, graph = _editor(client)
    set_node(graph, "fx_5", points=9)
    resp = _post(client, url, graph, "save")
    assert resp.status_code == 302
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5")["settings"]["points"] == 9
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


def test_check_returns_problems_ports_and_cleared_binds_and_stores_nothing(client):
    _stage, rule_set, url, graph = _editor(client)
    stored = copy.deepcopy(rule_set.definition)
    model.node(graph, "in_evac_lop")["binds"] = "line.exit"  # a tick field on a count node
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
        "type": "points",
        "label": "score",
        "min": 1,
        "max": 1,
    }
    assert data["summaries"]["pp_gap"] == "+10 each"
    assert "final" not in data["summaries"]
    assert any("Lack of progress in the evacuation zone" in c for c in data["cleared"])
    rule_set.refresh_from_db()
    assert rule_set.definition == stored


def test_node_form_shows_a_problem_under_its_field_and_lists_connect_targets(client):
    _stage, _rule_set, url, _ = _editor(client)
    graph = _small().graph
    resp = _post(client, url, graph, "node_form", node="fl")
    page = resp.content.decode()
    assert resp.status_code == 200
    assert "data-graph-form" in page and 'data-field="value"' in page
    # The floor's missing number is shown under its own field.
    field = page.split('data-field="value"')[1].split("</div>")[0:3]
    assert any("needs a number" in part for part in field)
    # Connect to… lists what the output can reach, and nothing that would loop or mismatch.
    assert "Connect" in page and "“Final score” · score" in page and "final/score" in page
    assert "“Five”" not in page.split("Connect points to…")[1]
    # Connections lists the wire into it, with the input's allowed range.
    assert "1..1" in page and "“Five”" in page


def test_node_form_for_a_new_node_has_its_fields_and_no_connections(client):
    _stage, _rule_set, url, _ = _editor(client)
    page = _post(client, url, _small().graph, "node_form", new_type="pointsPer").content.decode()
    assert 'data-new-type="pointsPer"' in page and 'data-field="points"' in page
    assert "Connect" not in page


def test_link_form_names_the_ends_and_offers_a_cap_on_points_links(client):
    _stage, _rule_set, url, _ = _editor(client)
    page = _post(client, url, _small().graph, "link_form", link="l1").content.decode()
    assert 'data-field="cap"' in page and "“Five”" in page and "“Not below”" in page


def test_apply_refuses_four_decimals_at_the_field(client):
    _stage, _rule_set, url, _ = _editor(client)
    b = _small()
    b.add("fc", "factorConst", "Factor", factorMilli=1100)
    refused = _post(
        client,
        url,
        b.graph,
        "apply",
        node="fc",
        values=json.dumps({"label": "Factor", "factorMilli": "1.3501"}),
    ).json()
    assert refused["ok"] is False and list(refused["errors"]) == ["factorMilli"]
    accepted = _post(
        client,
        url,
        b.graph,
        "apply",
        node="fc",
        values=json.dumps({"label": "Boost", "factorMilli": "1.35"}),
    ).json()
    assert accepted["ok"] is True
    assert accepted["item"]["settings"]["factorMilli"] == 1350
    assert accepted["item"]["label"] == "Boost" and accepted["item"]["id"] == "fc"


def test_apply_makes_a_new_node_with_the_id_the_page_chose(client):
    _stage, _rule_set, url, _ = _editor(client)
    values = json.dumps({"label": "Ten each", "points": "10"})
    made = _post(
        client, url, _small().graph, "apply", new_type="pointsPer", id="n7", values=values
    ).json()
    assert made["ok"] and made["item"]["id"] == "n7" and made["item"]["type"] == "pointsPer"
    taken = _post(
        client, url, _small().graph, "apply", new_type="pointsPer", id="fx", values=values
    )
    assert taken.status_code == 400


def test_connect_refuses_a_loop_with_the_reason(client):
    _stage, _rule_set, url, _ = _editor(client)
    b = GraphBuilder("line", "Loop")
    b.add("a", "sum")
    b.add("b", "sum")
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
    set_node(graph, "fx_5", points=9)
    model.node(graph, "pp_gap")["label"] = "Gap worth"
    page = _post(client, url, graph, "try", try_run="").content.decode()
    assert 'name="graph"' in page and "Not saved yet." in page
    assert "Renamed “Gap points” to “Gap worth”." in page
    assert "Changed the settings of “Showed up: 5”." in page
    assert (
        'id="rg-canvas"' in page and 'id="rg-palette"' in page and 'aria-label="Problems"' in page
    )
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5")["settings"]["points"] == 5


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
    set_node(graph, "fx_5", points=9)
    resp = _post(client, url, graph, "try", try_run=str(run.pk))
    page = resp.content.decode()
    assert resp.status_code == 200
    assert f"Score with these changes: <strong>{run.score + 4}</strong>" in page
    assert f"Scored now: {run.score}" in page
    label = dict(preview.run_choices(rule_set))[str(run.pk)]
    assert label in page and f"#{run.pk}" not in label
    rule_set.refresh_from_db()
    assert model.node(rule_set.definition, "fx_5")["settings"]["points"] == 5
    assert RescueRun.objects.get(pk=run.pk).score == run.score
    # A made-up run is a blank run, not an error page.
    assert _post(client, url, graph, "try", try_run="abc").status_code == 200


def test_try_with_a_graph_that_cannot_score_says_so_and_scores_nothing(client):
    _stage, _rule_set, url, graph = _editor(client)
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != "rnd"]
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
    b.add("fx", "fixed", points=1)
    b.link("fx.points", "final.score")
    assert _post(client, url, b.graph, "save").status_code == 302
    rule_set.refresh_from_db()
    assert model.is_graph(rule_set.definition)


def test_a_graph_made_from_plain_inputs_saves_and_scores(client):
    _stage, rule_set, url, _ = _editor(client)
    b = GraphBuilder("line", "Plain")
    b.add("tk", "ticks", "Ticks", countAs="number")
    b.add("c", "count", "Count", min=0)
    b.add("l", "list", "Rows", fields=[{"key": "ok", "label": "Ok", "kind": "tick"}])
    b.add("rc", "rowCount", "Rows ok", mode="ticked", field="ok")
    for key, pts in (("tk", 10), ("c", 5), ("rc", 3)):
        b.add(f"pp_{key}", "pointsPer", points=pts)
    b.link("tk.ticked", "pp_tk.count")
    b.link("c.count", "pp_c.count")
    b.link("l.rows", "rc.rows")
    b.link("rc.count", "pp_rc.count")
    b.add("s", "sum")
    b.many(["pp_tk.points", "pp_c.points", "pp_rc.points"], "s.terms")
    b.link("s.out", "final.score")
    assert _post(client, url, b.graph, "save").status_code == 302
    rule_set.refresh_from_db()
    run = {
        "tk": [{"done": True, "n": 2}, {"done": True, "n": 1}],
        "c": 4,
        "l": [{"ok": True}, {"ok": False}, {"ok": True}],
    }
    assert evaluate(rule_set.definition, run).score == 3 * 10 + 4 * 5 + 2 * 3
