"""Browser check of the Scoring graph tab: the palette holds only the node kinds the scores need,
and a changed setting is saved. The rule graph editor's own behaviour is tested in
test_rescue_rule_graph*.py."""

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from documents.models import RankingSettings
from documents.tests.factories import DocumentFactory, ReviewBlockFactory, ReviewQuestionFactory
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


def test_a_document_is_picked_by_name_and_its_questions_fold_out(host_page, smoke):
    league = LeagueFactory(
        tournament=smoke.tournament, league_type="rescue", abbrev="RSC", catalog_key="rescue_line"
    )
    poster = DocumentFactory(league=league, name="Poster", counts_toward_ranking=True)
    report = DocumentFactory(league=league, name="Report", counts_toward_ranking=False)
    for document, title in ((poster, "Look"), (report, "Structure")):
        ReviewQuestionFactory(review_block=ReviewBlockFactory(document=document), title=title)
    page = host_page
    page.goto(
        reverse("rescue:ranking_graph", kwargs={"slug": smoke.tournament.slug})
        + f"?league={league.pk}"
    )
    page.wait_for_function("window.RuleGraph")
    node = next(
        n
        for n in rg.graph(page)["nodes"]
        if n["type"] == "assessed" and n["settings"]["part"] == f"document:{poster.pk}"
    )

    dialog = rg.open_pop_up(page, node["id"])
    choice = f'input[type=radio][value="document:{report.pk}"]'
    block = dialog.locator("[data-pl-popover]").filter(has=page.locator(choice))
    block.locator("[data-pl-pop-btn]").click()
    block.locator(choice).check()
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()

    card = page.locator(f"#rg-node-{node['id']}")
    expect(card).to_contain_text("Report")
    card.get_by_role("button", name="Questions (1)").click()
    key = rg.settings(page, node["id"])["questions"][0]["key"]
    expect(card.locator(f'.rg-port[data-port="q.{key}"]')).to_be_visible()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Scores follow the new graph straight away.")).to_be_visible()
    saved = RankingSettings.objects.get(league=league).scoring_graph
    stored = next(n for n in saved.definition["nodes"] if n["id"] == node["id"])
    assert stored["settings"]["part"] == f"document:{report.pk}"
