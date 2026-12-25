"""The changelog parser and the What's new page."""

import pytest
from django.urls import reverse

from core.changelog import loader
from core.changelog.loader import get_releases, parse_changelog
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


@pytest.mark.sweep
def test_parse_changelog_escapes_raw_html():
    releases = parse_changelog("## 2026-12-15\n\n### Added\n- <script>alert(1)</script>\n")
    html = releases[0].sections[0].entries[0].html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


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
