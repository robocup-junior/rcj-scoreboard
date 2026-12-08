"""Browser checks for the Rescue rule sets: the Rules card, the editor and the library copy."""

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.models import RescueRun
from rescue.rules import library
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import rule_set_for, score_run
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.test_judging_line import _map_with_two_checkpoints
from rescue.tests.views_helpers import _run_stage


def _rescue_stage(smoke):
    league = LeagueFactory(tournament=smoke.tournament, league_type="rescue", abbrev="RSC")
    return _run_stage(league=league)


def _scored_run(stage):
    run = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    )
    for name, value in score_run(run, {"tiles": {"1": ["checkpoint"]}, "LoPs": [0, 0]}).items():
        setattr(run, name, value)
    run.status = RescueRun.Status.SCORED
    run.save()
    return run


def _stage_url(smoke, stage):
    return f"/t/{smoke.tournament.slug}/leagues/RSC/stages/{stage.pk}/rescue/"


def _showed_up(rule_set) -> str:
    node = next(n for n in rule_set.definition["nodes"] if n["id"] == "fx_5.out")
    return node["settings"]["value"]


def test_edit_a_node_save_once_and_re_score_the_run(host_page, smoke):
    page = host_page
    stage = _rescue_stage(smoke)
    run = _scored_run(stage)
    old_score = run.score
    rule_set = rule_set_for(stage)
    page.goto(_stage_url(smoke, stage))
    expect(page.get_by_text("Rescue Line 2026").first).to_be_visible()
    page.locator("a.card-link", has_text="Rules").click()
    page.get_by_role("link", name="Edit the rules").click()
    page.wait_for_function("window.RuleGraph")
    # The 5 points for showing up become 7: one pop-up, one Save.
    page.locator('[id="rg-node-fx_5.out"]').focus()
    page.keyboard.press("Enter")
    dialog = page.locator("#rg-dialog")
    dialog.get_by_label("Number", exact=True).fill("7")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    rule_set.refresh_from_db()
    assert _showed_up(rule_set) == "5"  # nothing stored yet
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved. Runs already scored keep").first).to_be_visible()
    rule_set.refresh_from_db()
    assert _showed_up(rule_set) == "7"
    page.goto(_stage_url(smoke, stage))
    expect(page.get_by_text("1 run to re-score")).to_be_visible()
    page.locator("a.card-link", has_text="Rules").click()
    expect(page.get_by_text("1 run was scored before the last rule change")).to_be_visible()
    page.get_by_role("link", name="Re-score with the current rules").click()
    expect(page.get_by_text("changed")).to_be_visible()
    page.get_by_role("button", name="Re-score 1 run").click()
    expect(page.get_by_text("Re-scored 1 run.")).to_be_visible()
    run.refresh_from_db()
    assert run.score == old_score + 2
    assert run.rule_version.number == 2


def test_copy_a_library_rule_set_from_the_stage_templates_tab(host_page, smoke):
    page = host_page
    library.load_bundled()
    stage = _rescue_stage(smoke)  # starts with its own copy of Line 2026
    base = library.library_rows().get(name="Rescue Line 2026")
    RescueRuleSet.objects.create(
        name="Rescue Line club rules",
        league_type=base.league_type,
        kind=base.kind,
        year=base.year,
        variant=base.variant,
        definition=base.definition,
    )
    rules = reverse(
        "rescue:stage_rules",
        kwargs={"slug": smoke.tournament.slug, "abbrev": "RSC", "pk": stage.pk},
    )
    page.goto(rules + "?tab=templates")
    expect(page.get_by_text("Rescue Maze 2026")).to_have_count(0)  # not this stage's league
    page.get_by_role("button", name="Copy to tournament").click()
    expect(page.get_by_text("Copied Rescue Line club rules")).to_be_visible()
