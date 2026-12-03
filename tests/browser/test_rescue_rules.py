"""Browser checks for the Rescue rule sets: the Rules card, the editor and the library copy."""

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.models import RescueRun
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


def test_edit_a_rule_and_re_score_the_run(host_page, smoke):
    page = host_page
    stage = _rescue_stage(smoke)
    run = _scored_run(stage)
    old_score = run.score
    page.goto(_stage_url(smoke, stage))
    expect(page.get_by_text("Rescue Line 2026").first).to_be_visible()
    page.locator("a.card-link", has_text="Rules").click()
    page.get_by_role("link", name="Edit", exact=True).click()
    # The gap card: 10 points become 12; each card saves on its own.
    card = page.locator(
        "#elements details.rule-card", has=page.locator('input[name="label"][value="Gap"]')
    )
    card.locator("summary").click()
    card.locator('input[name="points_values"]').fill("12")
    card.get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved. Runs already scored keep").first).to_be_visible()
    expect(page.get_by_text("12 points per Gap").first).to_be_visible()
    # The card for the shown-up bonus changes the score of a re-scored run.
    bonus = page.locator(
        "#bonuses details.rule-card", has=page.locator('input[name="label"][value="Showed up"]')
    )
    bonus.locator("summary").click()
    bonus.locator('input[name="constant"]').fill("7")
    bonus.get_by_role("button", name="Save").click()
    page.goto(_stage_url(smoke, stage))
    expect(page.get_by_text("1 run scored with an older version")).to_be_visible()
    page.locator("a.card-link", has_text="Rules").click()
    expect(page.get_by_text("1 run scored with version 1")).to_be_visible()
    page.get_by_role("link", name="Re-score with the current rules").click()
    expect(page.get_by_text("changed")).to_be_visible()
    page.get_by_role("button", name="Re-score 1 run").click()
    run.refresh_from_db()
    assert run.score == old_score + 2
    assert run.rule_version.number == 2


def test_add_and_remove_an_element(host_page, smoke):
    page = host_page
    stage = _rescue_stage(smoke)
    rule_set = rule_set_for(stage)
    page.goto(f"/t/{smoke.tournament.slug}/rescue/rule-sets/{rule_set.pk}/")
    form = page.locator('form[aria-label="Add to Scoring elements"]')
    form.locator('input[name="label"]').fill("Bridge")
    form.get_by_role("button", name="Add").click()
    new = page.locator("details.rule-card", has=page.locator('input[name="label"][value="Bridge"]'))
    expect(new).to_have_count(1)
    new.locator("summary").click()
    new.get_by_role("button", name="Remove").click()
    expect(page.locator('input[name="label"][value="Bridge"]')).to_have_count(0)


def test_copy_a_library_rule_set_from_the_stage_templates_tab(host_page, smoke):
    page = host_page
    stage = _rescue_stage(smoke)
    rules = reverse(
        "rescue:stage_rules",
        kwargs={"slug": smoke.tournament.slug, "abbrev": "RSC", "pk": stage.pk},
    )
    page.goto(rules + "?tab=templates")
    expect(page.get_by_text("Rescue Maze 2026")).to_have_count(0)  # not this stage's league
    row = page.locator("tr", has_text="Rescue Line 2024")
    row.get_by_role("button", name="Copy to tournament").click()
    expect(page.get_by_text("Copied Rescue Line 2024")).to_be_visible()
