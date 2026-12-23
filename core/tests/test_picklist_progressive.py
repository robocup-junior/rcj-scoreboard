"""Progressive widget markup and shipped-JS controls, without a browser-layout claim."""

from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from core.web.widgets import PickList
from soccer.tests.factories import RefereeFactory
from tests.helpers import run_node

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


ZONE_ROWS = [("a", "A"), ("b", "B")]


@pytest.mark.parametrize(
    "widget, label",
    [
        (PickList(choices=[(1, "Alpha"), (2, "Beta")], popover="Teams"), "Teams"),
        (PickList(choices=[(1, "Alpha"), (2, "Beta")], single=True, label="Team"), "Team"),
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


def test_select_all_is_asked_for_and_only_for_multi_lists():
    multi = str(PickList(choices=ZONE_ROWS, select_all=True).render("z", []))
    assert "data-select-all" in multi and "Select all" not in multi  # the script adds the tick
    plain = str(PickList(choices=ZONE_ROWS).render("z", []))
    assert "data-select-all" not in plain
    single = str(PickList(choices=ZONE_ROWS, single=True, select_all=True).render("z", "a"))
    assert "data-select-all" not in single


def test_a_form_field_looks_like_a_form_control_and_a_filter_like_the_bar_button():
    field = Tags(str(PickList(choices=[(1, "A")], single=True).render("t", 1))).tags
    bar = Tags(str(PickList(choices=[(1, "A")], popover="Leagues").render("t", [1]))).tags
    assert "form-select" in next(a for t, a in field if t == "button")["class"]
    assert "pl-pop-btn" in next(a for t, a in bar if t == "button")["class"]
    assert next(a for _, a in bar if "data-pl-popover" in a)["data-empty"] == "all"
    assert next(a for _, a in field if "data-pl-popover" in a)["data-empty"] == "None"


def test_referee_conflicts_use_one_picklist_search_with_school_labels(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    TeamFactory(league=league, name="Gamma", organizations=["Lindenschule"])
    referee = RefereeFactory(tournament=tournament)
    html = host_client.get(
        reverse("tournament:person_edit", kwargs={"slug": tournament.slug, "pk": referee.person_id})
    ).content.decode()
    assert 'data-search-label="Find a team or school"' in html
    assert "Gamma (Lindenschule)" in html
    assert 'id="referee-conflict-search"' not in html
    assert "referee_conflict_filter.js" not in html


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


def test_tournament_create_preselects_zone_and_lists_its_regions_first():
    data = run_node(Path(__file__).with_name("js") / "tournament_create.cjs")
    assert data["fresh"]["checkedZone"] == ["Europe/Berlin"]
    assert [v for v in data["fresh"]["regionOrder"] if v] == ["c", "a", "b"]
    assert data["fresh"]["regionListRefreshed"] is True
    assert data["legacy"]["checkedZone"] == ["Asia/Kolkata"]
    assert data["legacy"]["zoneListRefreshed"] is True
    assert data["rerender"]["checkedZone"] == ["Europe/Berlin"]
