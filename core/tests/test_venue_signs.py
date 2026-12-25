"""Sign batches read tournament data and never change the standings template."""

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from reportlab.pdfgen.canvas import Canvas

from core.models import Field, StandingsTemplate
from core.standings_pdf.render import template_png
from core.tests.factories import FieldFactory
from tests.helpers import change, url

pytestmark = pytest.mark.usefixtures("media_root")


def _sheet(width):
    data = BytesIO()
    canvas = Canvas(data, pagesize=(width, 500))
    canvas.drawString(40, 470, "Event")
    canvas.save()
    return data.getvalue()


def _background(width):
    return ContentFile(template_png(_sheet(width)), name="artwork.png")


def test_room_and_league_use_saved_artwork_or_a_one_off_upload_and_stale_artwork_is_refused(
    host_client, tournament, league
):
    room = FieldFactory(tournament=tournament, group=Field.Group.ROOM, name="Interviews")
    FieldFactory(tournament=tournament, name="Practice")
    saved = StandingsTemplate.objects.create(
        tournament=tournament,
        filename="results.pdf",
        background=_background(480),
        box=[10, 20, 80, 65],
    )
    page_url = url("venue_signs", tournament)
    data = {
        "sign": [f"field-{room.pk}", f"league-{league.pk}"],
        "action": "branded",
        "token": host_client.get(page_url).context["token"],
        "left": 5,
        "top": 15,
        "width": 90,
        "height": 80,
    }
    with pdfium.PdfDocument(host_client.post(page_url, data).content) as doc:
        assert len(doc) == 2
        assert doc[0].get_width() == 480
        assert room.name in doc[0].get_textpage().get_text_bounded()
        assert league.name in doc[1].get_textpage().get_text_bounded()
    data["artwork"] = SimpleUploadedFile("venue.pdf", _sheet(640))
    with pdfium.PdfDocument(host_client.post(page_url, data).content) as doc:
        assert doc[0].get_width() == 640
    saved.refresh_from_db()
    assert saved.box == [10, 20, 80, 65]
    assert saved.filename == "results.pdf"

    # A batch is refused when the artwork was replaced after the page opened.
    opened = host_client.get(page_url).context["token"]
    change(saved, background=_background(640), digest="replaced")
    data.pop("artwork")
    data["token"] = opened
    data["sign"] = [f"league-{league.pk}"]
    response = host_client.post(page_url, data)
    assert response.status_code == 409
    assert response.json()["stale"] is True


def test_a_bad_sign_batch_is_refused(host_client, tournament, league):
    page_url = url("venue_signs", tournament)
    # A location from another tournament.
    here = FieldFactory(tournament=tournament)
    elsewhere = FieldFactory()
    response = host_client.post(
        page_url, {"action": "plain", "sign": [f"field-{here.pk}", f"field-{elsewhere.pk}"]}
    )
    assert response.status_code == 400
    # A bad font or colour.
    for invalid in ({"font": "missing"}, {"name_color": "red"}, {"accent_color": "#01234g"}):
        response = host_client.post(
            page_url, {"action": "plain", "sign": f"league-{league.pk}", **invalid}
        )
        assert response.status_code == 400, invalid
    # An empty selection.
    response = host_client.post(page_url, {"action": "plain"})
    assert response.status_code == 400
    assert response.json() == {"error": "Select at least one sign."}
