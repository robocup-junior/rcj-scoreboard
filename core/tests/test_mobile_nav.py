"""Tests for the mobile navigation drawer in ``templates/base.html``.

On wide screens the sidebar is a permanent rail; below 760px the theme
parks it off-canvas and exposes a hamburger (``.nav-toggle``) in the
topbar that ``static/js/nav.js`` wires to a drawer. These tests pin the
server-rendered contract that the JS and CSS depend on: the toggle and
its ARIA hooks render for authenticated users (who have a sidebar) and
are absent for anonymous callers (who don't).
"""

import pytest
from django.urls import reverse

from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")


class TestMobileNavToggle:
    def test_toggle_renders_for_authenticated_user(self, client):
        user = UserFactory()
        client.force_login(user)
        html = client.get(HOME).content.decode()
        assert 'class="nav-toggle"' in html
        # The button must point at the sidebar it controls, and the
        # sidebar must carry the matching id for aria-controls to resolve.
        assert 'aria-controls="app-sidebar"' in html
        assert 'id="app-sidebar"' in html
        # Starts collapsed; nav.js flips this to "true" on open.
        assert 'aria-expanded="false"' in html
        # Scrim element is present for the JS to bind a dismiss handler.
        assert 'class="nav-scrim"' in html

    def test_toggle_absent_for_anonymous_user(self, client):
        """Anonymous callers have no sidebar, so the drawer trigger and
        scrim must not render."""
        html = client.get(HOME).content.decode()
        assert "nav-toggle" not in html
        assert "nav-scrim" not in html
        assert 'id="app-sidebar"' not in html

    def test_nav_script_loaded(self, client):
        """The drawer is inert without its script; pin that base.html
        ships it."""
        user = UserFactory()
        client.force_login(user)
        html = client.get(HOME).content.decode()
        assert "js/nav.js" in html
