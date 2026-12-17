"""Browser check of the Scoring graph tab: the palette holds only the node kinds the scores need,
and a changed setting is saved. The rule graph editor's own behaviour is tested in
test_rescue_rule_graph*.py."""

from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from documents.models import RankingSettings
from documents.tests.factories import DocumentFactory, ReviewBlockFactory, ReviewQuestionFactory
from tests.browser import rule_graph as rg


def open_editor(page, smoke, league):
    """From the Scoring graph list, Edit opens the league's editor."""
    page.goto(reverse("rescue:ranking_graph", kwargs={"slug": smoke.tournament.slug}))
    page.get_by_role("link", name=f"Edit the scoring graph of {league.name}").click()
    page.wait_for_function("window.RuleGraph")


def test_the_palette_offers_only_scoring_nodes_and_a_changed_setting_is_saved(host_page, smoke):
    league = LeagueFactory(
        tournament=smoke.tournament, league_type="rescue", abbrev="RSC", catalog_key="rescue_line"
    )
    DocumentFactory(league=league, name="Poster", counts_toward_ranking=True)
    page = host_page
    open_editor(page, smoke, league)

    expect(rg.palette_row(page, "Median")).to_be_visible()
    expect(page.locator("[data-rg-palette] .rg-chip", has_text="Tick")).to_have_count(0)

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


def test_the_picked_document_shows_its_name_on_the_node_and_is_saved(host_page, smoke):
    league = LeagueFactory(
        tournament=smoke.tournament, league_type="rescue", abbrev="RSC", catalog_key="rescue_line"
    )
    poster = DocumentFactory(league=league, name="Poster", counts_toward_ranking=True)
    report = DocumentFactory(league=league, name="Report", counts_toward_ranking=False)
    for document in (poster, report):
        ReviewQuestionFactory(review_block=ReviewBlockFactory(document=document), title="Look")
    page = host_page
    open_editor(page, smoke, league)
    node = next(
        n
        for n in rg.graph(page)["nodes"]
        if n["type"] == "assessed" and n["settings"]["part"] == f"document:{poster.pk}"
    )

    dialog = rg.open_pop_up(page, node["id"])
    # The library graph's own name ("Document 1") is a name the host chose: it stays with a pick.
    # A node named for its document follows the pick, so name it for Poster first.
    dialog.get_by_label("Name", exact=True).fill("Poster")
    choice = f'input[type=radio][value="document:{report.pk}"]'
    block = dialog.locator("[data-pl-popover]").filter(has=page.locator(choice))
    block.locator("[data-pl-pop-btn]").click()
    block.locator(choice).check()
    dialog.get_by_role("button", name="Apply").click()
    expect(page.locator(f"#rg-node-{node['id']}")).to_contain_text("Report")

    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Scores follow the new graph straight away.")).to_be_visible()
    saved = RankingSettings.objects.get(league=league).scoring_graph
    stored = next(n for n in saved.definition["nodes"] if n["id"] == node["id"])
    assert stored["settings"]["part"] == f"document:{report.pk}"


def test_an_info_box_opens_with_the_keyboard_in_the_palette_and_in_a_node_pop_up(host_page, smoke):
    """The info boxes are built by script: the palette's "i" and the pop-up's "i" both open with
    Enter, show the example table and close with Escape."""
    league = LeagueFactory(
        tournament=smoke.tournament, league_type="rescue", abbrev="RSC", catalog_key="rescue_line"
    )
    DocumentFactory(league=league, name="Poster", counts_toward_ranking=True)
    page = host_page
    open_editor(page, smoke, league)

    palette_info = page.get_by_role("group", name="Add a node").locator(
        'summary[aria-label="About Normalize"]'
    )
    palette_info.focus()
    page.keyboard.press("Enter")
    box = palette_info.locator("xpath=..")
    expect(box.get_by_role("cell", name="Team B", exact=True).first).to_be_visible()
    page.keyboard.press("Escape")
    expect(box.get_by_role("cell", name="Team B", exact=True).first).to_be_hidden()

    normalize = next(n for n in rg.graph(page)["nodes"] if n["type"] == "normalize")
    dialog = rg.open_pop_up(page, normalize["id"])
    pop_up_info = dialog.locator('summary[aria-label="About Normalize"]')
    pop_up_info.focus()
    page.keyboard.press("Enter")
    expect(dialog.get_by_role("cell", name="Team B", exact=True).first).to_be_visible()
