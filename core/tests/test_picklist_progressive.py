"""Progressive widget markup and shipped-JS controls, without a browser-layout claim."""

import json
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from core.widgets import PickList
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_popover_renders_visible_checkbox_panel_and_real_submit_without_js():
    html = PickList(choices=[(1, "Alpha"), (2, "Beta")], popover="Teams").render("team", [2])
    tags = Tags(str(html)).tags
    panel = next(a for _, a in tags if "data-pl-pop-panel" in a)
    assert "hidden" not in panel
    assert any(tag == "button" and a.get("type") == "submit" for tag, a in tags)
    assert any(
        a.get("name") == "team" and a.get("value") == "2" and "checked" in a for _, a in tags
    )


def test_referee_conflicts_use_one_picklist_search_with_school_labels(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    TeamFactory(league=league, name="Gamma", organizations=["Lindenschule"])
    referee = RefereeFactory(tournament=tournament)
    html = host_client.get(
        reverse("tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": referee.pk})
    ).content.decode()
    assert 'data-search-label="Find a team or school"' in html
    assert "Gamma (Lindenschule)" in html
    assert 'id="referee-conflict-search"' not in html
    assert "referee_conflict_filter.js" not in html


def test_shipped_picklist_collapses_after_init_and_keeps_search_and_close_behavior():
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("js") / "picklist_progressive.cjs")],
        check=True,
        capture_output=True,
        text=True,
    )
    data = json.loads(result.stdout)
    assert data["initialized"] == {"panelHidden": True, "triggerHidden": False}
    assert data["opened"] is True
    assert data["unchangedSubmissions"] == 0
    assert data["schoolSearch"] == [False, True]
    assert data["teamSearch"] == [False, True]
    assert data["leagueSearch"] == [True, False]
    assert data["hiddenSelection"] == ["2"]
    assert data["changedSubmissions"] == 1
    assert data["postedValues"] == ["1", "2"]
