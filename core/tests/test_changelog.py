"""The changelog parser and the What's new page."""

import datetime
import logging

import pytest
from django.urls import reverse

from core.changelog import loader
from core.changelog.loader import get_releases, parse_changelog
from core.tests.factories import UserFactory
from core.tests.sidebar_helpers import sidebar_html
from core.views import changelog as changelog_views
from core.views import tournament as tournament_views

pytestmark = pytest.mark.django_db

SAMPLE = """# What changed

## 2026-12-15

### Added
- **Calendar** Public schedules rotate on venue TVs.

## 2026-12-14

### Added
- **Standings** Standings print as venue signs.

### Fixed
- **Leagues** Renaming a code renames its matches too.
"""


def test_parse_changelog_groups_and_orders_releases():
    releases = parse_changelog(SAMPLE)
    assert [release.date for release in releases] == [
        datetime.date(2026, 12, 15),
        datetime.date(2026, 12, 14),
    ]
    assert [section.title for section in releases[1].sections] == ["Added", "Fixed"]
    assert [section.kind for section in releases[1].sections] == ["added", "fixed"]
    entry = releases[0].sections[0].entries[0].html
    assert entry.startswith("<strong>Calendar</strong> ")
    assert "Public schedules rotate on venue TVs." in entry


def test_parse_changelog_escapes_raw_html():
    releases = parse_changelog("## 2026-12-15\n\n### Added\n- <script>alert(1)</script>\n")
    html = releases[0].sections[0].entries[0].html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_parse_changelog_joins_continuation_lines():
    releases = parse_changelog(
        "## 2026-12-15\n\n### Added\n- **Calendar** first line\n  second line\n"
    )
    entry = releases[0].sections[0].entries[0].html
    assert entry == "<strong>Calendar</strong> first line second line"


@pytest.mark.parametrize(
    "text",
    [
        "### Added\n- item\n",
        "## 15-12-2026\n### Added\n- item\n",
        "## 2026-12-15\n- item\n",
        "## 2026-12-15\n### Added\nplain text\n",
        "## 2026-12-15\n### Added\n- item\n## 2026-12-15\n### Fixed\n- item\n",
        "## 2026-02-31\n### Added\n- item\n",
        "## 2026-12-15\n### Deprecated\n- item\n",
    ],
)
def test_parse_changelog_rejects_malformed_files(text):
    with pytest.raises(ValueError):
        parse_changelog(text)


def test_shipped_changelog_parses():
    assert get_releases()


@pytest.fixture
def releases(monkeypatch):
    releases = parse_changelog(SAMPLE)
    monkeypatch.setattr(changelog_views, "get_releases", lambda: releases)
    monkeypatch.setattr(tournament_views, "latest_release", lambda: releases[0])
    return releases


def test_whats_new_redirects_visitors_to_login(client, releases):
    response = client.get(reverse("core:whats_new"))
    assert response.status_code == 302
    assert reverse("accounts:login") in response["Location"]


def test_whats_new_lists_releases_newest_first(client, releases):
    client.force_login(UserFactory())
    response = client.get(reverse("core:whats_new"))
    html = response.content.decode()
    assert response.status_code == 200
    assert 'id="release-2026-12-15"' in html
    assert 'id="release-2026-12-14"' in html
    assert html.index('id="release-2026-12-15"') < html.index('id="release-2026-12-14"')
    assert "Public schedules rotate on venue TVs." in html
    assert "Renaming a code renames its matches too." in html


def test_home_shows_the_latest_release_to_signed_in_users(client, releases):
    client.force_login(UserFactory())
    html = client.get(reverse("core:home")).content.decode()
    assert "changelog-card" in html
    assert "Public schedules rotate on venue TVs." in html
    assert "Renaming a code renames its matches too." not in html
    assert f'href="{reverse("core:whats_new")}"' in html


def test_home_hides_the_release_card_from_visitors(client, releases):
    html = client.get(reverse("core:home")).content.decode()
    assert "changelog-card" not in html


@pytest.mark.parametrize("content", ["", "## not-a-date\n", None])
def test_unavailable_changelog_hides_notes_without_error(client, tmp_path, monkeypatch, content):
    path = tmp_path / "CHANGELOG.md"
    if content is not None:
        path.write_text(content)
    monkeypatch.setattr(loader, "CHANGELOG_PATH", path)
    client.force_login(UserFactory())

    home = client.get(reverse("core:home"))
    assert home.status_code == 200
    assert "changelog-card" not in home.content.decode()

    whats_new = client.get(reverse("core:whats_new"))
    assert whats_new.status_code == 200
    assert "changelog-release" not in whats_new.content.decode()


def test_unavailable_changelog_logs_once(client, tmp_path, monkeypatch, caplog):
    path = tmp_path / "CHANGELOG.md"
    path.write_text("## not-a-date\n")
    monkeypatch.setattr(loader, "CHANGELOG_PATH", path)
    client.force_login(UserFactory())

    with caplog.at_level(logging.ERROR, logger="core.changelog.loader"):
        client.get(reverse("core:home"))
        client.get(reverse("core:whats_new"))

    assert len(caplog.records) == 1


def test_sidebar_links_to_whats_new(client, releases):
    client.force_login(UserFactory())
    aside = sidebar_html(client, reverse("core:whats_new"))
    assert f'href="{reverse("core:whats_new")}"' in aside
