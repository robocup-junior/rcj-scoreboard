"""Browser check of the Scoring graph tab: the palette holds only the node kinds the scores need,
a changed setting and a picked document are saved, and the info boxes open with the keyboard. The
rule graph editor's own behaviour is tested in test_rescue_rule_graph*.py."""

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


def test_the_scoring_graph_palette_settings_document_pick_and_info_boxes(host_page, smoke):
    league = LeagueFactory(
        tournament=smoke.tournament, league_type="rescue", abbrev="RSC", catalog_key="rescue_line"
    )
    poster = DocumentFactory(league=league, name="Poster", counts_toward_ranking=True)
    report = DocumentFactory(league=league, name="Report", counts_toward_ranking=False)
    for document in (poster, report):
        ReviewQuestionFactory(review_block=ReviewBlockFactory(document=document), title="Look")
    page = host_page
    open_editor(page, smoke, league)
    nodes = rg.graph(page)["nodes"]

    # stage: the palette offers only scoring nodes
    expect(rg.palette_row(page, "Median")).to_be_visible()
    expect(page.locator("[data-rg-palette] .rg-chip", has_text="Tick")).to_have_count(0)

    # stage: the palette's info box opens with the keyboard, shows the example table, closes with Escape
    palette_info = page.get_by_role("group", name="Add a node").locator(
        'summary[aria-label="About Normalize"]'
    )
    palette_info.focus()
    page.keyboard.press("Enter")
    box = palette_info.locator("xpath=..")
    expect(box.get_by_role("cell", name="Team B", exact=True).first).to_be_visible()
    page.keyboard.press("Escape")
    expect(box.get_by_role("cell", name="Team B", exact=True).first).to_be_hidden()

    # stage: a changed setting
    trim = next(n for n in nodes if n["type"] == "trim")
    dialog = rg.open_pop_up(page, trim["id"])
    dialog.get_by_label("Drop this many highest and lowest").fill("2")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()

    # stage: the picked document shows its name on the node
    node = next(
        n
        for n in nodes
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

    # stage: the pop-up's info box opens with the keyboard too
    normalize = next(n for n in nodes if n["type"] == "normalize")
    dialog = rg.open_pop_up(page, normalize["id"])
    pop_up_info = dialog.locator('summary[aria-label="About Normalize"]')
    pop_up_info.focus()
    page.keyboard.press("Enter")
    expect(dialog.get_by_role("cell", name="Team B", exact=True).first).to_be_visible()
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()

    # stage: both changes are saved
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Scores follow the new graph straight away.")).to_be_visible()
    saved = RankingSettings.objects.get(league=league).scoring_graph.definition["nodes"]
    stored = {n["id"]: n for n in saved}
    assert stored[trim["id"]]["settings"]["drop"] == 2
    assert stored[node["id"]]["settings"]["part"] == f"document:{report.pk}"
