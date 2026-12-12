"""Browser check of the Scoring graph tab: the palette holds only the node kinds the scores need,
and a changed setting is saved. The rule graph editor's own behaviour is tested in
test_rescue_rule_graph*.py."""

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from documents.models import RankingSettings
from documents.tests.factories import DocumentFactory
from tests.browser import rule_graph as rg


def test_the_palette_offers_only_scoring_nodes_and_a_changed_setting_is_saved(host_page, smoke):
    league = LeagueFactory(
        tournament=smoke.tournament, league_type="rescue", abbrev="RSC", catalog_key="rescue_line"
    )
    DocumentFactory(league=league, name="Poster", counts_toward_ranking=True)
    page = host_page
    page.goto(
        reverse("rescue:ranking_graph", kwargs={"slug": smoke.tournament.slug})
        + f"?league={league.pk}"
    )
    page.wait_for_function("window.RuleGraph")

    palette = page.locator("#rg-palette")
    expect(palette.get_by_role("button", name="Median", exact=True)).to_be_visible()
    expect(palette.get_by_role("button", name="Tick", exact=True)).to_have_count(0)

    trim = next(n for n in rg.graph(page)["nodes"] if n["type"] == "trim")
    dialog = rg.open_pop_up(page, trim["id"])
    dialog.get_by_label("Drop this many highest and lowest").fill("2")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()

    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Scores follow the new graph straight away.")).to_be_visible()
    saved = RankingSettings.objects.get(league=league).scoring_graph
    stored = next(n for n in saved.definition["nodes"] if n["id"] == trim["id"])
    assert stored["settings"]["drop"] == 2
