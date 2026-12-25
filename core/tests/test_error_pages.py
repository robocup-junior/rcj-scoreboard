"""``500.html`` / ``404.html``, and the window round trip that must never end on an empty page."""

import pytest
from django.template.loader import get_template
from django.test import Client
from django.urls import reverse

from core.models import Field

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_a_failing_view_shows_the_500_page_not_a_blank_one(host, tournament, league, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(Field, "for_items", boom)
    client = Client(raise_request_exception=False)
    client.force_login(host)
    url = reverse("tournament:locations", kwargs={"slug": tournament.slug})
    response = client.get(url)
    assert response.status_code == 500
    assert b"Something went wrong" in response.content
    # Neither page needs a request or a context, so nothing in it can fail again.
    for name in ("500.html", "404.html"):
        assert "{%" not in get_template(name).template.source, name
