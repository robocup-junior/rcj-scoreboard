"""The changelog parser and the What's new page."""

import pytest
from django.urls import reverse

from core.changelog import loader
from core.changelog.loader import parse_changelog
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


@pytest.fixture
def releases(tmp_path, monkeypatch):
    path = tmp_path / "CHANGELOG.md"
    path.write_text(SAMPLE)
    monkeypatch.setattr(loader, "CHANGELOG_PATH", path)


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
