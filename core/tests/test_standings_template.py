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


def test_the_standings_sheet_downloads_saves_and_refuses_stale_or_bad_uploads(
    host_client, league, tournament, template
):
    box = {"left": 5, "top": 15, "width": 90, "height": 80}
    # A stage download in another league uses the same sheet, branded or plain.
    other = LeagueFactory(tournament=tournament)
    other_stage = StageFactory(league=other)
    completed(other_stage, *entered_teams(other_stage, "Brünn", "Delta"), 3, 0)
    other_url = _url(other, other_stage)
    with pdfium.PdfDocument(host_client.get(other_url, {"download": "branded"}).content) as doc:
        page = doc[0]
        assert page.get_size() == (520, 720)
        assert "Brünn" in page.get_textpage().get_text_bounded()
    with pdfium.PdfDocument(host_client.get(other_url, {"download": "plain"}).content) as doc:
        assert doc[0].get_width() == pytest.approx(595, abs=1)

    # A refused replacement, or one over 10 MB, keeps the saved sheet.
    response = host_client.post(
        _url(league),
        {"action": "save", "artwork": _artwork(), "left": 50, "top": 15, "width": 80, "height": 70},
    )
    assert response.status_code == 400
    assert StandingsTemplate.objects.get(pk=template.pk).box == template.box
    big = SimpleUploadedFile("big.pdf", b"%PDF-" + bytes(10 * 1024 * 1024), "application/pdf")
    response = host_client.post(_url(league), {"action": "save", "artwork": big, **box})
    assert response.status_code == 400
    assert response.json() == {"error": "Choose a PDF up to 10 MB."}
    assert StandingsTemplate.objects.get(pk=template.pk).digest == template.digest

    # A same-name replacement shows in the activity.
    response = host_client.post(
        _url(league), {"action": "save", "artwork": _artwork("Summer Cup"), **box}
    )
    assert response.json() == {"ok": True}
    replaced = StandingsTemplate.objects.get(pk=template.pk)
    assert (replaced.filename, replaced.box) == (template.filename, template.box)
    entry = LogEntry.objects.get_for_object(template).latest("pk")
    assert entry.changes_dict["digest"] == [template.digest, replaced.digest]

    # An editor opened before another save is refused, after a new artwork or a new placement.
    for change in ("artwork", "placement"):
        opened = _opened(host_client, _url(league))
        if change == "artwork":
            theirs = {"artwork": _artwork("Winter Cup"), **box}
        else:
            theirs = {**box, "top": 10}
        host_client.post(_url(league), {"action": "save", **theirs})
        replaced = StandingsTemplate.objects.get(pk=template.pk)
        moved = {**box, "left": 10, "width": 60}
        response = host_client.post(_url(league), {"action": "save", "token": opened, **moved})
        assert response.status_code == 409, change
        assert response.json()["stale"] is True
        assert StandingsTemplate.objects.get(pk=template.pk).box == replaced.box

    # A failed template download returns to the export page.
    stage = StageFactory(league=league)
    completed(stage, *entered_teams(stage, "Robotics " * 13, "Delta"), 3, 0)
    url = _url(league, stage)
    small = {"left": 0, "top": 0, "width": 39, "height": 20}
    response = host_client.post(
        url, {"action": "save", "token": _opened(host_client, url), **small}
    )
    assert response.json() == {"ok": True}
    response = host_client.get(url, {"download": "branded", "next": "/t/"})
    assert response.status_code == 302
    assert response.url == f"{url}?next=%2Ft%2F"
    page = host_client.get(response.url).content.decode()
    assert "needs more room" in page
    assert 'href="/t/"' in page
    assert "?next=%2Ft%2F&amp;download=branded" in page

    # Removing the sheet from any league's export removes it for the tournament.
    host_client.post(other_url, {"action": "remove"})
    assert not StandingsTemplate.objects.filter(tournament=tournament).exists()


def test_the_editor_is_in_the_readers_language_and_the_sheet_in_english(host_client, league):
    stage = StageFactory(league=league)
    completed(stage, *entered_teams(stage, "Alpha", "Beta"), 3, 0)
    german = {"HTTP_ACCEPT_LANGUAGE": "de"}
    page = host_client.get(_url(league, stage), **german).content.decode()
    assert '<html lang="de">' in page
    sheets = [
        host_client.get(_url(league, stage), {"download": "plain"}, **language).content
        for language in ({}, german)
    ]
    texts = []
    for sheet in sheets:
        with pdfium.PdfDocument(sheet) as doc:
            texts.append(doc[0].get_textpage().get_text_bounded())
    assert texts[0] == texts[1]
