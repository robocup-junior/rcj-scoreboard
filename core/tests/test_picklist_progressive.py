"""Progressive widget markup and shipped-JS controls, without a browser-layout claim."""

from html.parser import HTMLParser

import pytest

from core.widgets import PickList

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
