"""Browser check of the scoring graph editor: its palette holds only the node kinds the scores need,
and a changed setting is saved. The rule graph editor's own behaviour is tested in
test_rescue_rule_graph*.py."""

from django.urls import reverse
from playwright.sync_api import expect

from documents.graphs import library
from tests.browser import rule_graph as rg


def test_the_palette_offers_only_scoring_nodes_and_a_changed_setting_is_saved(host_page, smoke):
    library.load_bundled()
    copy = library.copy_one(library.default_for("document"), smoke.tournament)
    page = host_page
    page.goto(
        reverse(
            "documents:scoring_graph_edit", kwargs={"slug": smoke.tournament.slug, "pk": copy.pk}
        )
    )
    page.wait_for_function("window.RuleGraph")

    palette = page.locator("#rg-palette")
    expect(palette.get_by_role("button", name="Median", exact=True)).to_be_visible()
    expect(palette.get_by_role("button", name="Tick", exact=True)).to_have_count(0)

    dialog = rg.open_pop_up(page, "combine")
    dialog.get_by_label("Drop this many highest and lowest").fill("2")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()

    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Scores follow the new graph straight away.")).to_be_visible()
    copy.refresh_from_db()
    combine = next(n for n in copy.definition["nodes"] if n["id"] == "combine")
    assert combine["settings"]["drop"] == 2
