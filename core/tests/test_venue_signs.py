"""Sign batches read tournament data and never change the standings template."""

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from reportlab.pdfgen.canvas import Canvas

from core.models import Field, StandingsTemplate
from core.standings_pdf.render import template_png
from core.tests.factories import FieldFactory


def _sheet(width):
    data = BytesIO()
    canvas = Canvas(data, pagesize=(width, 500))
    canvas.drawString(40, 470, "Event")
    canvas.save()
    return data.getvalue()


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def _background(width):
    return ContentFile(template_png(_sheet(width)), name="artwork.png")


def test_room_and_league_use_saved_artwork_or_a_one_off_upload(host_client, tournament, league):
    room = FieldFactory(tournament=tournament, group=Field.Group.ROOM, name="Interviews")
    FieldFactory(tournament=tournament, name="Practice")
    saved = StandingsTemplate.objects.create(
        tournament=tournament,
        filename="results.pdf",
        background=_background(480),
        box=[10, 20, 80, 65],
    )
    url = reverse("tournament:venue_signs", kwargs={"slug": tournament.slug})
    data = {
        "sign": [f"field-{room.pk}", f"league-{league.pk}"],
        "action": "branded",
        "token": host_client.get(url).context["token"],
        "left": 5,
        "top": 15,
        "width": 90,
        "height": 80,
    }
    with pdfium.PdfDocument(host_client.post(url, data).content) as doc:
        assert len(doc) == 2
        assert doc[0].get_width() == 480
        assert room.name in doc[0].get_textpage().get_text_bounded()
        assert league.name in doc[1].get_textpage().get_text_bounded()
    data["artwork"] = SimpleUploadedFile("venue.pdf", _sheet(640))
    with pdfium.PdfDocument(host_client.post(url, data).content) as doc:
        assert doc[0].get_width() == 640
    saved.refresh_from_db()
    assert saved.box == [10, 20, 80, 65]
    assert saved.filename == "results.pdf"


def test_reject_batch_with_location_from_another_tournament(host_client, tournament):
    here = FieldFactory(tournament=tournament)
    elsewhere = FieldFactory()
    url = reverse("tournament:venue_signs", kwargs={"slug": tournament.slug})
    response = host_client.post(
        url, {"action": "plain", "sign": [f"field-{here.pk}", f"field-{elsewhere.pk}"]}
    )
    assert response.status_code == 400


@pytest.mark.parametrize(
    "invalid", [{"font": "missing"}, {"name_color": "red"}, {"accent_color": "#01234g"}]
)
def test_bad_sign_style_is_refused(host_client, tournament, league, invalid):
    url = reverse("tournament:venue_signs", kwargs={"slug": tournament.slug})
    response = host_client.post(url, {"action": "plain", "sign": f"league-{league.pk}", **invalid})
    assert response.status_code == 400


def test_empty_selection_is_refused(host_client, tournament, league):
    url = reverse("tournament:venue_signs", kwargs={"slug": tournament.slug})
    response = host_client.post(url, {"action": "plain"})
    assert response.status_code == 400
    assert response.json() == {"error": "Select at least one sign."}


def test_signs_refuse_artwork_replaced_after_the_page_opened(host_client, tournament, league):
    saved = StandingsTemplate.objects.create(
        tournament=tournament,
        filename="results.pdf",
        background=_background(480),
        digest="first",
        box=[10, 20, 80, 65],
    )
    url = reverse("tournament:venue_signs", kwargs={"slug": tournament.slug})
    opened = host_client.get(url).context["token"]
    saved.background, saved.digest = _background(640), "replaced"
    saved.save()
    data = {
        "sign": [f"league-{league.pk}"],
        "action": "branded",
        "token": opened,
        "left": 5,
        "top": 15,
        "width": 90,
        "height": 80,
    }
    response = host_client.post(url, data)
    assert response.status_code == 409
    assert response.json()["stale"] is True
