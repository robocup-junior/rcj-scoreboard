"""Progressive widget markup and shipped-JS controls, without a browser-layout claim."""

from html.parser import HTMLParser
from pathlib import Path

import pytest

from core.web.widgets import PickList, PickOne
from tests.helpers import run_node

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


@pytest.mark.parametrize(
    "widget, label",
    [
        (PickList(choices=[(1, "Alpha"), (2, "Beta")], popover="Teams"), "Teams"),
        (PickOne("Team", choices=[(1, "Alpha"), (2, "Beta")]), "Team"),
    ],
)
def test_every_picklist_is_a_closed_field_whose_list_works_without_js(widget, label):
    """The field button is hidden until the script runs; without it the list is shown and
    posts; there is no Apply button."""
    tags = Tags(str(widget.render("team", 2))).tags
    shell = next(a for _, a in tags if "data-pl-popover" in a)
    assert shell["data-label"] == label
    button = next(a for tag, a in tags if tag == "button")
    assert "data-pl-pop-btn" in button and "hidden" in button
    assert button["aria-expanded"] == "false" and button["aria-haspopup"] == "dialog"
    panel = next(a for _, a in tags if "data-pl-pop-panel" in a)
    assert "hidden" not in panel
    assert [tag for tag, _ in tags].count("button") == 1  # no Apply
    assert any(
        a.get("name") == "team" and a.get("value") == "2" and "checked" in a for _, a in tags
    )


def test_shipped_picklist_searches_counts_and_offers_search_from_five_rows():
    data = run_node(Path(__file__).with_name("js") / "picklist_progressive.cjs")
    assert data["schoolSearch"] == [False, True, True, True, True]
    assert data["teamSearch"] == [False, True, True, True, True]
    assert data["leagueSearch"] == [True, False, False, False, False]
    assert data["hiddenSelection"] == ["2"]
    assert data["ticked"] == [["1", "2"]]
    assert data["selectAll"] == {
        "values": ["1", "2", "3", "4", "5"],
        "events": 1,
        "checked": True,
        "unticksShownOnly": ["2", "3", "4", "5"],  # the search showed only Gamma
        "state": {"checked": False, "indeterminate": False},
        "stateAfter": {"checked": False, "indeterminate": True},
        "cleared": [],
    }
    assert data["single"] == {
        "before": ["v0"],
        "afterApi": {"noneChecked": True, "values": [], "count": "0 selected"},
        "afterClick": {"noneChecked": True, "values": [], "count": "0 selected"},
        "noNoneHasClear": False,
    }
    # The "none" row does not count: four teams and "none" get no search box, five teams do.
    assert data["search"] == {"fourRowsAndNone": False, "fiveRows": True}
