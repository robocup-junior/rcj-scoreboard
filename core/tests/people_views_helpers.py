"""Helpers shared between tests, moved out of ``test_people_views``."""

import pytest
from django.urls import reverse


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


@pytest.fixture
def tour(public_tournament):
    """Public on purpose: volunteer data must stay host-only even then.

    No default roles (#413): these tests are about the file's own roles, and a default
    would add staff grants and the staff confirmation to every import.
    """
    public_tournament.default_roles.clear()
    return public_tournament
