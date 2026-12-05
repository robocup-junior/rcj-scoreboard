"""Browser checks for the Rescue rule sets: the Rules card, the editor and the library copy."""

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.models import RescueRun
from rescue.rules import library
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


def _editor_url(smoke, stage):
    return reverse(
        "rescue:rule_set_edit",
        kwargs={
            "slug": smoke.tournament.slug,
            "abbrev": "RSC",
            "pk": stage.pk,
            "rule_set": rule_set_for(stage).pk,
        },
    )


def _index(rule_set, section, key):
    return next(i for i, e in enumerate(rule_set.definition[section]) if e["key"] == key)


def test_edit_two_cards_save_once_and_re_score_the_run(host_page, smoke):
    page = host_page
    stage = _rescue_stage(smoke)
    run = _scored_run(stage)
    old_score = run.score
    rule_set = rule_set_for(stage)
    gap, showed_up = _index(rule_set, "elements", "gap"), _index(rule_set, "bonuses", "showed_up")
    page.goto(_stage_url(smoke, stage))
    expect(page.get_by_text("Rescue Line 2026").first).to_be_visible()
    page.locator("a.card-link", has_text="Rules").click()
    page.get_by_role("link", name="Edit the rules").click()
    # One form: edit a scoring element, switch to Bonuses, edit one there, save both at once.
    page.locator(f"#elements-{gap} summary").click()
    page.locator(f"#elements-{gap}-points_fixed").fill("12")
    page.get_by_role("link", name="Bonuses").click()
    page.locator(f"#bonuses-{showed_up} summary").click()
    page.locator(f"#bonuses-{showed_up}-constant").fill("7")
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved. Runs already scored keep").first).to_be_visible()
    rule_set.refresh_from_db()
    assert rule_set.definition["elements"][gap]["points"] == 12
    assert rule_set.definition["bonuses"][showed_up]["constant"] == 7
    page.goto(_stage_url(smoke, stage))
    expect(page.get_by_text("1 run to re-score")).to_be_visible()
    page.locator("a.card-link", has_text="Rules").click()
    expect(page.get_by_text("1 run was scored before the last rule change")).to_be_visible()
    page.get_by_role("link", name="Re-score with the current rules").click()
    expect(page.get_by_text("changed")).to_be_visible()
    page.get_by_role("button", name="Re-score 1 run").click()
    run.refresh_from_db()
    assert run.score == old_score + 2
    assert run.rule_version.number == 2


def test_add_and_remove_change_the_page_and_only_save_stores_them(host_page, smoke):
    page = host_page
    stage = _rescue_stage(smoke)
    rule_set = rule_set_for(stage)
    count = len(rule_set.definition["elements"])
    page.goto(_editor_url(smoke, stage))
    page.get_by_role("button", name="Add scoring element").click()
    new = page.locator(f"#elements-{count}")
    expect(new).to_have_attribute("open", "")
    new.locator(f"#elements-{count}-label").fill("Bridge")
    rule_set.refresh_from_db()
    assert len(rule_set.definition["elements"]) == count  # nothing stored yet
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved.").first).to_be_visible()
    rule_set.refresh_from_db()
    assert rule_set.definition["elements"][-1]["label"] == "Bridge"
    page.locator(f"#elements-{count} summary").click()
    page.locator(f"#elements-{count}").locator('button[value^="remove:"]').click()
    expect(page.locator(f"#elements-{count}-label")).to_have_count(0)
    rule_set.refresh_from_db()
    assert len(rule_set.definition["elements"]) == count + 1  # Remove is only in the draft
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved.").first).to_be_visible()
    rule_set.refresh_from_db()
    assert len(rule_set.definition["elements"]) == count


def test_the_editor_shows_only_the_fields_of_the_chosen_points_and_warns_before_leaving(
    host_page, smoke
):
    page = host_page
    stage = _rescue_stage(smoke)
    gap = _index(rule_set_for(stage), "elements", "gap")
    page.goto(_editor_url(smoke, stage))
    leave = "() => { const e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; }"
    assert page.evaluate(leave) is False
    page.locator(f"#elements-{gap} summary").click()
    expect(page.locator(f"#elements-{gap}-points_fixed")).to_be_visible()
    expect(page.locator(f"#elements-{gap}-qty_0_k")).to_be_hidden()
    page.locator(
        f"#elements-{gap} .pl-pop", has=page.locator(f"#elements-{gap}-points_kind")
    ).get_by_role("button").click()
    page.locator(f'#elements-{gap}-points_kind input[value="by_quantity"]').check()
    expect(page.locator(f"#elements-{gap}-qty_0_k")).to_be_visible()
    expect(page.locator(f"#elements-{gap}-points_fixed")).to_be_hidden()
    assert page.evaluate(leave) is True


def test_copy_a_library_rule_set_from_the_stage_templates_tab(host_page, smoke):
    page = host_page
    library.load_bundled()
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


def test_a_value_typed_into_a_card_stays_with_it_when_a_card_above_is_removed(host_page, smoke):
    page = host_page
    stage = _rescue_stage(smoke)
    rule_set = rule_set_for(stage)
    first, second = (e["key"] for e in rule_set.definition["elements"][:2])
    page.goto(_editor_url(smoke, stage))
    page.locator("#elements-1 summary").click()
    page.locator("#elements-1-max_total").fill("1.5")  # not a whole number
    page.locator("#elements-0 summary").click()
    page.locator('#elements-0 button[value="remove:elements:0"]').click()
    # The second card is now the first, with its typed value and its problem.
    expect(page.locator("#elements-0-max_total")).to_have_value("1.5")
    expect(page.locator("#elements-0 .pill.danger")).to_be_visible()
    page.locator("#elements-0-max_total").fill("4")
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved.").first).to_be_visible()
    rule_set.refresh_from_db()
    saved = {e["key"]: e for e in rule_set.definition["elements"]}
    assert first not in saved and saved[second]["max_total"] == 4
    assert sum("max_total" in e for e in saved.values()) == 1


def test_the_final_score_tab_shows_the_calculation_and_a_ticked_off_bonus_stops_counting(
    host_page, smoke
):
    page = host_page
    stage = _rescue_stage(smoke)
    run = _scored_run(stage)
    old_score = run.score
    rule_set = rule_set_for(stage)
    showed_up = _index(rule_set, "bonuses", "showed_up")
    page.goto(_editor_url(smoke, stage))
    page.get_by_role("link", name="Final score").click()
    expect(
        page.get_by_text("Final score = (points from the scoring elements + bonuses)")
    ).to_be_visible()
    page.locator("#final-0-counts_bonuses_showed_up").uncheck()
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(page.get_by_text("Saved.").first).to_be_visible()
    rule_set.refresh_from_db()
    assert rule_set.definition["bonuses"][showed_up]["counts"] is False
    page.get_by_role("link", name="Final score").click()
    expect(page.locator("#final-0-counts_bonuses_showed_up")).not_to_be_checked()
    page.goto(_stage_url(smoke, stage))
    page.locator("a.card-link", has_text="Rules").click()
    page.get_by_role("link", name="Re-score with the current rules").click()
    page.get_by_role("button", name="Re-score 1 run").click()
    run.refresh_from_db()
    assert run.score < old_score
