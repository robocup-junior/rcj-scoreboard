"""``500.html`` / ``404.html``, and the window round trip that must never end on an empty page."""

import pytest
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse

from core.models import Field
from core.tests.factories import FieldFactory, StageFactory
from soccer.models import FieldAvailability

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

    monkeypatch.setattr(Field, "usable_by", boom)
    client = Client(raise_request_exception=False)
    client.force_login(host)
    url = reverse(
        "tournament:field_list", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    response = client.get(url)
    assert response.status_code == 500
    assert b"Something went wrong" in response.content


@pytest.mark.parametrize("scope", ["league", "tournament"])
def test_saving_a_window_lands_on_a_page_with_content(host_client, tournament, league, scope):
    """The round trip from auto-place ends on the stage's confirm page, never an empty one."""
    stage = StageFactory(league=league, stage_type="round_robin")
    back = reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    field = FieldFactory(tournament=tournament, name="Table 1")
    kwargs = {"slug": tournament.slug, "pk": field.pk}
    name = "field_availability_create_all"
    if scope == "league":
        kwargs["abbrev"] = league.abbrev
        name = "availability_create"
    data = {
        "date": tournament.start_date.isoformat(),
        "starts_at": "09:00",
        "ends_at": "12:00",
        "next": back,
    }
    response = host_client.post(reverse(f"tournament:{name}", kwargs=kwargs), data, follow=True)
    assert response.redirect_chain[-1][0] == back
    assert response.status_code == 200
    assert b"<h1" in response.content and b"</html>" in response.content
    assert FieldAvailability.objects.filter(field=field).count() == 1
