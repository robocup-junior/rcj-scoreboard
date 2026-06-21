"""Tests for the site footer in ``templates/base.html``.

The footer is rendered on every page from the base shell. It holds two
outbound links (Source, RoboCup Junior) and the deployed-commit hash,
the latter sourced from ``core.context_processors.deployment_metadata``
and shown only when a commit SHA resolves. Before this module landed,
the commit hash lived as a ``.commit-badge`` pill in the topbar; these
tests pin its new home and guard the move from regressing.
"""

import pytest
from django.urls import reverse

from core import context_processors

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")

GITHUB_REPO = "https://github.com/robocup-junior/rcj-scoreboard"
ROBOCUP_JUNIOR = "https://junior.robocup.org"


class TestFooterLinks:
    def test_footer_renders_outbound_links(self, client):
        """The footer's two outbound links are present for anonymous
        callers (the footer is full-width and shows on every page)."""
        html = client.get(HOME).content.decode()
        assert 'class="site-footer"' in html
        assert f'href="{GITHUB_REPO}"' in html
        assert ">Source<" in html
        assert f'href="{ROBOCUP_JUNIOR}"' in html
        assert ">RoboCup Junior<" in html

    def test_topbar_no_longer_has_commit_badge(self, client):
        """Regression: the deployed-commit hash moved out of the topbar
        into the footer. The old ``.commit-badge`` class must be gone."""
        html = client.get(HOME).content.decode()
        assert "commit-badge" not in html


class TestFooterCommit:
    def test_commit_link_shown_when_resolved(self, client, monkeypatch):
        """When a commit SHA resolves, the footer renders it as a mono
        link to that GitHub commit."""
        sha = "0123456789abcdef0123456789abcdef01234567"
        monkeypatch.setattr(context_processors, "deployed_commit", lambda: sha)
        html = client.get(HOME).content.decode()
        assert f'href="{GITHUB_REPO}/commit/{sha}"' in html
        # Bare 7-char short hash is the link text.
        assert ">" + sha[:7] + "<" in html
        assert "site-footer-commit" in html

    def test_commit_link_hidden_when_unresolved(self, client, monkeypatch):
        """A source checkout with no resolvable commit hides only the
        commit link; the outbound links still render."""
        monkeypatch.setattr(context_processors, "deployed_commit", lambda: None)
        html = client.get(HOME).content.decode()
        assert "site-footer-commit" not in html
        # The links group survives.
        assert f'href="{GITHUB_REPO}"' in html
