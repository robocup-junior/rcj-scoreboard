import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders
from django.urls import reverse

VENDORED = [
    "vendor/bootstrap/bootstrap.min.css",
    "vendor/bootstrap/bootstrap.bundle.min.js",
    "vendor/sortablejs/Sortable.min.js",
]


def test_no_page_or_stylesheet_asks_google_for_a_font():
    """The site serves its typefaces itself (static/fonts/), so Google never gets a visitor's
    address. Every template, stylesheet and script of the site is read."""
    asks = re.compile(r"fonts\.(googleapis|gstatic)\.com", re.IGNORECASE)
    files = [
        path
        for folder in ("templates", "static")
        for path in (Path(settings.BASE_DIR) / folder).rglob("*")
        if path.suffix in {".html", ".txt", ".css", ".js", ".svg"}
    ]
    assert len(files) > 500
    assert [
        str(path.relative_to(settings.BASE_DIR))
        for path in files
        if asks.search(path.read_text(encoding="utf-8", errors="replace"))
    ] == []


@pytest.mark.sweep
@pytest.mark.django_db
def test_base_template_loads_vendored_assets_not_a_cdn(client):
    html = client.get(reverse("core:home")).content.decode()
    assert "cdn.jsdelivr.net" not in html
    for path in VENDORED:
        assert f"/static/{path.rpartition('.')[0]}" in html


@pytest.mark.sweep
@pytest.mark.parametrize("path", VENDORED)
def test_vendored_asset_is_collectable(path):
    assert finders.find(path)
