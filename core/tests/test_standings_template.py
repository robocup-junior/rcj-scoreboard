"""One host-managed sheet across a tournament's standings exports."""

from io import BytesIO

import pypdfium2 as pdfium
import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from reportlab.pdfgen.canvas import Canvas

from core.models import StandingsTemplate
from core.tests.factories import LeagueFactory, StageFactory
from soccer.tests.standings_views_helpers import completed, entered_teams


def _url(league, stage=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    if stage:
        return reverse("tournament:stage_standings_pdf", kwargs={**kwargs, "pk": stage.pk})
    return reverse("tournament:league_standings_pdf", kwargs=kwargs)


def _artwork():
    buf = BytesIO()
    canvas = Canvas(buf, pagesize=(520, 720))
    canvas.drawString(35, 686, "Winter Cup")
    canvas.save()
    return SimpleUploadedFile("winter.pdf", buf.getvalue(), content_type="application/pdf")


@pytest.fixture
def template(host_client, league):
    response = host_client.post(
        _url(league),
        {"action": "save", "artwork": _artwork(), "left": 5, "top": 15, "width": 90, "height": 80},
    )
    assert response.json() == {"ok": True}
    return StandingsTemplate.objects.get(tournament=league.tournament)


def test_stage_download_in_another_league_uses_the_same_sheet(host_client, tournament, template):
    other = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=other)
    completed(stage, *entered_teams(stage, "Brünn", "Delta"), 3, 0)
    url = _url(other, stage)
    with pdfium.PdfDocument(host_client.get(url, {"download": "branded"}).content) as doc:
        page = doc[0]
        assert page.get_size() == (520, 720)
        assert "Brünn" in page.get_textpage().get_text_bounded()
    with pdfium.PdfDocument(host_client.get(url, {"download": "plain"}).content) as doc:
        assert doc[0].get_width() == pytest.approx(595, abs=1)
    assert "background" not in LogEntry.objects.get_for_object(template).get().changes_dict
    host_client.post(url, {"action": "remove"})
    assert not StandingsTemplate.objects.filter(tournament=tournament).exists()


def test_refused_replacement_keeps_the_saved_sheet(host_client, league, template):
    response = host_client.post(
        _url(league),
        {"action": "save", "artwork": _artwork(), "left": 50, "top": 15, "width": 80, "height": 70},
    )
    assert response.status_code == 400
    assert StandingsTemplate.objects.get(pk=template.pk).box == template.box


def test_upload_over_10_mb_is_refused(host_client, league):
    big = SimpleUploadedFile("big.pdf", b"%PDF-" + bytes(10 * 1024 * 1024), "application/pdf")
    response = host_client.post(
        _url(league),
        {"action": "save", "artwork": big, "left": 5, "top": 15, "width": 90, "height": 80},
    )
    assert response.status_code == 400
    assert response.json() == {"error": "Choose a PDF up to 10 MB."}
    assert not StandingsTemplate.objects.filter(tournament=league.tournament).exists()
