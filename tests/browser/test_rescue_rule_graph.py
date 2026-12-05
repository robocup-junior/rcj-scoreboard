"""Browser checks for the rule graph editor."""

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.rules.service import rule_set_for
from rescue.tests.views_helpers import _run_stage


def _open_editor(page, smoke):
    league = LeagueFactory(tournament=smoke.tournament, league_type="rescue", abbrev="RSC")
    stage = _run_stage(league=league)
    rule_set = rule_set_for(stage)
    url = reverse(
        "rescue:rule_set_edit",
        kwargs={
            "slug": smoke.tournament.slug,
            "abbrev": "RSC",
            "pk": stage.pk,
            "rule_set": rule_set.pk,
        },
    )
    page.goto(url)
    page.wait_for_function("window.RuleGraph")
    return rule_set


def test_the_problem_list_follows_the_draft(host_page, smoke):
    page = host_page
    rule_set = _open_editor(page, smoke)
    problems = page.get_by_role("list", name="Problems")
    expect(page.locator("#rg-problem-count")).to_have_text("No problems")
    # Cut every wire: the Final score has nothing feeding it.
    page.evaluate("RuleGraph.update((g) => { g.links = []; })")
    expect(problems.get_by_role("button", name="Final score", exact=False).first).to_be_visible()
    expect(page.locator("#rg-problem-count")).not_to_have_text("No problems")
    # An input nobody linked to a judge field is a note, listed after the errors.
    page.evaluate(
        """() => RuleGraph.update((g) => {
            g.nodes.push({id: RuleGraph.newId("n"), type: "tick", label: "Loose tick",
                          settings: {}, pos: {x: 10, y: 10}});
        })"""
    )
    note = problems.locator("li[data-level=note]", has_text="is not linked to")
    expect(note).to_have_count(1)
    expect(note).to_contain_text("Loose tick")
    levels = page.eval_on_selector_all("#rg-problems li", "els => els.map(e => e.dataset.level)")
    assert levels == sorted(levels, key=lambda level: level != "error")
    assert page.locator("#rg-graph").input_value() != ""
    rule_set.refresh_from_db()
    assert not any(n["label"] == "Loose tick" for n in rule_set.definition["nodes"])
