"""``500.html`` / ``404.html``, and the window round trip that must never end on an empty page."""

import pytest
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse

from core.models import Field

pytestmark = pytest.mark.django_db


def test_500_page_renders_without_a_request_or_context():
    html = render_to_string("500.html")
    assert "Something went wrong" in html
    assert "{%" not in html


def test_404_page_renders():
    assert "Page not found" in render_to_string("404.html")


def test_unknown_url_shows_the_404_page(host_client, tournament):
    response = host_client.get(f"/t/{tournament.slug}/no-such-page/")
    assert response.status_code == 404
    assert b"Page not found" in response.content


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
