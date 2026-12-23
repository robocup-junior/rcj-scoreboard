"""The changelog parser and the What's new page."""

import datetime
import logging

import pytest
from django.urls import reverse

from core.changelog import loader
from core.changelog.loader import get_releases, parse_changelog
from core.tests.factories import UserFactory
from core.tests.sidebar_helpers import sidebar_html
from core.web import context_processors

pytestmark = pytest.mark.django_db

SAMPLE = """# What changed

## 2026-12-14

### Added
- **Standings** Standings print as venue signs.

### Fixed
- **Leagues** Renaming a code renames its matches too.

## 2026-12-15

### Added
- **Calendar** Public schedules rotate on venue TVs.
"""


@pytest.mark.sweep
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


@pytest.mark.sweep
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
        "## 2026-12-15\n",
        "## 2026-12-15\n### Added\n### Fixed\n- item\n",
        "## 2026-12-15\n### Added\n- item\n### \n- more\n",
        "## 2026-12-15\n### Added\n- item\n##### Details\n",
        "## 2026-12-15\n### Added\n- item\n- \n",
        "## 2026-12-15\n### Added\nplain text\n",
        "## 2026-12-15\n### Added\n- item\n## 2026-12-15\n### Fixed\n- item\n",
        "## 2026-02-31\n### Added\n- item\n",
        "## 2026-12-15\n### Deprecated\n- item\n",
    ],
)
def test_parse_changelog_rejects_malformed_files(text):
    with pytest.raises(ValueError):
        parse_changelog(text)


@pytest.mark.sweep
def test_shipped_changelog_parses():
    assert get_releases()


@pytest.fixture
def releases(tmp_path, monkeypatch):
    path = tmp_path / "CHANGELOG.md"
    path.write_text(SAMPLE)
    monkeypatch.setattr(loader, "CHANGELOG_PATH", path)


@pytest.mark.sweep
def test_whats_new_lists_both_releases(client, releases):
    client.force_login(UserFactory())
    response = client.get(reverse("core:whats_new"))
    html = response.content.decode()
    assert response.status_code == 200
    assert 'id="release-2026-12-15"' in html
    assert 'id="release-2026-12-14"' in html
    assert "Public schedules rotate on venue TVs." in html
    assert "Renaming a code renames its matches too." in html


@pytest.mark.sweep
def test_home_shows_the_latest_release_to_signed_in_users(client, releases):
    client.force_login(UserFactory())
    html = client.get(reverse("core:home")).content.decode()
    assert "changelog-card" in html
    assert "Public schedules rotate on venue TVs." in html
    assert "Renaming a code renames its matches too." not in html
    assert f'href="{reverse("core:whats_new")}"' in html


@pytest.mark.sweep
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


@pytest.mark.sweep
def test_unavailable_changelog_logs_once(client, tmp_path, monkeypatch, caplog):
    path = tmp_path / "CHANGELOG.md"
    path.write_text("## not-a-date\n")
    monkeypatch.setattr(loader, "CHANGELOG_PATH", path)
    client.force_login(UserFactory())

    with caplog.at_level(logging.ERROR, logger="core.changelog.loader"):
        client.get(reverse("core:home"))
        client.get(reverse("core:whats_new"))

    assert len(caplog.records) == 1


@pytest.mark.parametrize("sha", ["0123456789abcdef0123456789abcdef01234567", None])
def test_sidebar_links_to_whats_new_with_or_without_a_build_id(client, monkeypatch, sha):
    monkeypatch.setattr(context_processors, "deployed_commit", lambda: sha)
    client.force_login(UserFactory())
    aside = sidebar_html(client, reverse("core:whats_new"))
    assert aside.count(f'href="{reverse("core:whats_new")}"') == 1
    if sha:
        assert sha[:7] in aside
    else:
        assert "None" not in aside
