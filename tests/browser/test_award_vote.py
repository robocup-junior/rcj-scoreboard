"""Browser checks for the community award vote (P-M12): the choice question's "Import teams..."
dialog on the item's settings page, and the team's own list on the portal."""

import os
import re

from playwright.sync_api import expect
from rescue.documents import DocumentConfig
from rescue.materials import seed_wide_item
from rescue.portal import get_or_create_team_profile

from core.tests.factories import LeagueFactory, TeamFactory
from tests.browser.conftest import assert_no_console_errors


def _shot(page, name):
    if os.environ.get("BROWSER_SHOTS"):
        page.screenshot(path=f"{os.environ['BROWSER_SHOTS']}/{name}.png", full_page=True)


def _world(smoke):
    se = smoke.league
    sl = LeagueFactory(tournament=smoke.tournament, abbrev="SL", league_type="soccer")
    rl = LeagueFactory(tournament=smoke.tournament, abbrev="RL", league_type="rescue")
    for league, names in ((se, ("Kiel", "Porto", "Silesia")), (sl, ("Lisbon", "Tuscany"))):
        for name in names:
            TeamFactory(
                league=league,
                name=f"Team {name}",
                regions=[name],
                organizations=["Escola Aurora" if name in ("Porto", "Lisbon") else "Gym"],
            )
    TeamFactory(league=rl, name="Flanders Foxes", regions=["Flanders"])
    config, _ = seed_wide_item(smoke.tournament, "community_award")
    return config


def test_the_import_dialog_filters_and_fills_the_list(host_page, smoke):
    page = host_page
    config = _world(smoke)
    page.goto(f"/t/{smoke.tournament.slug}/materials/items/{config.pk}/")
    expect(page.get_by_role("button", name="Import teams…")).to_be_visible()
    expect(page.get_by_text('No options yet. Use "Import teams…".')).to_be_visible()
    page.get_by_role("button", name="Import teams…").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.get_by_text("11 of 11 matching teams will be imported.")).to_be_visible()
    _shot(page, "award-import-dialog")
    dialog.get_by_label("Organization contains").fill("aurora")
    expect(dialog.get_by_text("2 of 2 matching teams will be imported.")).to_be_visible()
    dialog.get_by_label("Organization contains").fill("")
    dialog.get_by_label("Team Kiel").uncheck()
    expect(dialog.get_by_text("10 of 11 matching teams will be imported.")).to_be_visible()
    dialog.get_by_role("button", name="RL", exact=True).click()
    expect(dialog.get_by_text("11 of 12 matching teams will be imported.")).to_be_visible()
    dialog.get_by_role("button", name="RL", exact=True).click()
    dialog.get_by_role("button", name="Import teams", exact=True).click()
    expect(page.get_by_text("10 teams imported from SMK, SL on")).to_be_visible()
    _shot(page, "award-imported")
    page.get_by_role("button", name="Save").click()
    page.wait_for_url(re.compile(f"/materials/items/{config.pk}/$"))
    config = DocumentConfig.objects.get(pk=config.pk)
    question = config.blocks[0]["questions"][0]
    labels = {o["label"] for o in question["options"]}
    assert len(labels) == 10 and "Team Kiel" not in labels
    assert {"Team Porto", "Team Silesia", "Team Lisbon", "Team Tuscany"} <= labels
    assert question["import"]["leagues"] == ["SMK", "SL"] and question["import"]["added"] == 10
    assert_no_console_errors(page)


def test_remove_all_asks_first_and_the_hint_says_when_teams_came_since(host_page, smoke):
    page = host_page
    config = _world(smoke)
    page.goto(f"/t/{smoke.tournament.slug}/materials/items/{config.pk}/")
    page.get_by_role("button", name="Import teams…").click()
    page.locator("dialog[open]").get_by_role("button", name="Import teams", exact=True).click()
    expect(page.get_by_text("11 teams imported from SMK, SL on")).to_be_visible()
    page.get_by_role("button", name="Save").click()
    page.wait_for_url(re.compile(f"/materials/items/{config.pk}/$"))
    TeamFactory(league=smoke.league, name="Team New", regions=["New"])
    page.reload()
    expect(page.get_by_text("1 team was added to the tournament since:")).to_be_visible()
    expect(page.get_by_role("button", name="Re-import")).to_be_visible()
    page.get_by_role("button", name="Remove all options").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.get_by_text("Remove all 11 options?")).to_be_visible()
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.get_by_text("11 teams imported from")).to_be_visible()
    page.get_by_role("button", name="Remove all options").click()
    page.locator("dialog[open]").get_by_role("button", name="Remove all 11 options").click()
    expect(page.get_by_text('No options yet. Use "Import teams…".')).to_be_visible()
    assert_no_console_errors(page)


def test_the_team_page_leaves_out_the_voters_own_team(page, smoke):
    config = _world(smoke)
    voter = smoke.league.teams.get(name="Team Kiel")
    blocks = config.blocks
    question = blocks[0]["questions"][0]
    question["options"] = [
        {"key": f"t{t.pk}", "label": t.name, "team_id": t.pk} for t in smoke.league.teams.all()
    ]
    config.blocks = blocks
    config.save()
    token = get_or_create_team_profile(voter).access_token
    page.goto(f"/t/{smoke.tournament.slug}/team/{voter.pk}/{token}/materials/{config.pk}/")
    options = page.locator("select[name=team] option")
    others = sorted(t.name for t in smoke.league.teams.exclude(pk=voter.pk))
    expect(options).to_have_text(["Choose…", *others])
    _shot(page, "award-team-view")
    assert_no_console_errors(page)
