import pytest
from django.urls import reverse

from core.web import context_processors

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")
GITHUB_REPO = "https://github.com/robocup-junior/rcj-scoreboard"


@pytest.mark.parametrize("sha", ["0123456789abcdef0123456789abcdef01234567", None])
def test_footer_links_and_optional_commit(client, monkeypatch, sha):
    monkeypatch.setattr(context_processors, "deployed_commit", lambda: sha)
    html = client.get(HOME).content.decode()
    assert f'href="{GITHUB_REPO}"' in html and ">Source<" in html
    assert 'href="https://junior.robocup.org"' in html and ">RoboCup Junior<" in html
    if sha:
        assert f'href="{GITHUB_REPO}/commit/{sha}"' in html
        assert 'class="site-footer-commit mono"' in html
        assert f">{sha[:7]}<" in html
    else:
        assert "site-footer-commit" not in html
