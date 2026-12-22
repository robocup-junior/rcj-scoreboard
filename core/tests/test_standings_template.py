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


def _artwork(title="Winter Cup"):
    buf = BytesIO()
    canvas = Canvas(buf, pagesize=(520, 720))
    canvas.drawString(35, 686, title)
    canvas.save()
    return SimpleUploadedFile("winter.pdf", buf.getvalue(), content_type="application/pdf")


def _opened(client, url):
    """The token of the template editor as the page renders it."""
    return client.get(url).context["token"]


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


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
    host_client.post(url, {"action": "remove"})
    assert not StandingsTemplate.objects.filter(tournament=tournament).exists()


def test_failed_template_download_returns_to_the_export_page(host_client, league, template):
    stage = StageFactory(league=league)
    completed(stage, *entered_teams(stage, "Robotics " * 13, "Delta"), 3, 0)
    url = _url(league, stage)
    box = {"left": 0, "top": 0, "width": 39, "height": 20}
    response = host_client.post(url, {"action": "save", "token": _opened(host_client, url), **box})
    assert response.json() == {"ok": True}
    response = host_client.get(url, {"download": "branded", "next": "/t/"})
    assert response.status_code == 302
    assert response.url == f"{url}?next=%2Ft%2F"
    page = host_client.get(response.url).content.decode()
    assert "needs more room" in page
    assert 'href="/t/"' in page
    assert "?next=%2Ft%2F&amp;download=branded" in page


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


def test_same_name_replacement_shows_in_activity(host_client, league, template):
    box = {"left": 5, "top": 15, "width": 90, "height": 80}
    response = host_client.post(
        _url(league), {"action": "save", "artwork": _artwork("Summer Cup"), **box}
    )
    assert response.json() == {"ok": True}
    replaced = StandingsTemplate.objects.get(pk=template.pk)
    assert (replaced.filename, replaced.box) == (template.filename, template.box)
    entry = LogEntry.objects.get_for_object(template).latest("pk")
    assert entry.changes_dict["digest"] == [template.digest, replaced.digest]


@pytest.mark.parametrize("change", ["artwork", "placement"])
def test_an_editor_opened_before_another_save_is_refused(host_client, league, template, change):
    opened = _opened(host_client, _url(league))
    box = {"left": 5, "top": 15, "width": 90, "height": 80}
    if change == "artwork":
        theirs = {"artwork": _artwork("Summer Cup"), **box}
    else:
        theirs = {**box, "top": 10}
    host_client.post(_url(league), {"action": "save", **theirs})
    replaced = StandingsTemplate.objects.get(pk=template.pk)
    moved = {**box, "left": 10, "width": 60}

    response = host_client.post(_url(league), {"action": "save", "token": opened, **moved})

    assert response.status_code == 409
    assert response.json()["stale"] is True
    assert StandingsTemplate.objects.get(pk=template.pk).box == replaced.box
