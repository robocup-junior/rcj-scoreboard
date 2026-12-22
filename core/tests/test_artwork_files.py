"""Badge and standings artwork as files (#748): names, downloads, history and clean-up."""

from io import BytesIO, StringIO
from pathlib import PurePosixPath

import pytest
from auditlog.models import LogEntry
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from PIL import Image

from core.artwork_files import MISSING, badge_path, owned, standings_path
from core.models import BadgeKind, StandingsTemplate
from core.tests.factories import TournamentFactory


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


def _download_url(tournament, name):
    return reverse("tournament:artwork_file", kwargs={"slug": tournament.slug, "file": name})


def _png_upload(colour):
    data = BytesIO()
    Image.new("RGB", (60, 40), colour).save(data, "PNG")
    return SimpleUploadedFile("art.png", data.getvalue(), "image/png")


def test_new_names_are_unique_and_belong_to_their_tournament_only():
    kind, template = BadgeKind(tournament_id=7, key="press"), StandingsTemplate(tournament_id=7)
    names = {
        badge_path(kind, "artwork.png"),
        badge_path(kind, "artwork.png"),
        badge_path(kind, "original.PDF"),
        standings_path(template, "original.jpg"),
    }
    assert len(names) == 4
    assert all(owned(name, 7) and not owned(name, 70) for name in names)


@pytest.mark.parametrize(
    "name",
    [
        "badges/7/../8/press.png",
        "badges/7/sub/press.png",
        "/badges/7/press.png",
        "uploads/7/press.png",
        "badges/7/press.svg",
        None,
    ],
)
def test_other_names_are_not_the_tournaments_artwork(name):
    assert not owned(name, 7)


@pytest.mark.django_db
def test_a_file_downloads_as_an_attachment_the_browser_does_not_sniff(host_client, tournament):
    path = badge_path(BadgeKind(tournament=tournament, key="press"), "original.pdf")
    name = default_storage.save(path, ContentFile(b"%PDF-1.7 <script>"))

    response = host_client.get(_download_url(tournament, name))

    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"] == f'attachment; filename="{PurePosixPath(name).name}"'
    assert response["X-Content-Type-Options"] == "nosniff"
    assert b"".join(response.streaming_content) == b"%PDF-1.7 <script>"


@pytest.mark.django_db
@pytest.mark.parametrize("stored", [True, False], ids=["another-tournaments-file", "missing"])
def test_a_file_that_is_not_this_tournaments_is_not_found(host_client, tournament, stored):
    other = TournamentFactory()
    name = f"badges/{other.pk if stored else tournament.pk}/press-gone.png"
    if stored:
        default_storage.save(name, ContentFile(b"png"))
    response = host_client.get(_download_url(tournament, name))
    assert response.status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["replace", "remove"])
def test_changed_artwork_keeps_the_old_file_and_activity_links_it(host_client, tournament, change):
    create = reverse("tournament:badge_kind_create", kwargs={"slug": tournament.slug})
    host_client.post(create, {"name": "Press", "artwork_file": _png_upload("red")})
    kind = tournament.badge_kinds.get(name="Press")
    old = kind.artwork.name
    edit = reverse("tournament:badge_kind_edit", kwargs={"slug": tournament.slug, "pk": kind.pk})
    if change == "replace":
        form = {"name": "Press", "artwork_file": _png_upload("blue")}
    else:
        form = {"name": "Press", "remove_artwork": "on"}

    host_client.post(edit, form)

    kind.refresh_from_db()
    assert kind.artwork.name != old
    assert default_storage.exists(old)
    assert LogEntry.objects.get_for_object(kind).latest("pk").changes_dict["artwork"][0] == old
    page = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert f'href="{_download_url(tournament, old)}"' in page.content.decode()


@pytest.mark.django_db
def test_deleting_a_tournament_deletes_its_artwork_folders_only(
    tournament, media, django_capture_on_commit_callbacks
):
    other = TournamentFactory()
    kept = [
        default_storage.save(f"{f}/{other.pk}/x.png", ContentFile(b"x"))
        for f in ("badges", "standings")
    ]
    for folder in ("badges", "standings"):
        default_storage.save(f"{folder}/{tournament.pk}/x.png", ContentFile(b"x"))

    with django_capture_on_commit_callbacks(execute=True):
        tournament.delete()

    assert not (media / "badges" / str(tournament.pk)).exists()
    assert not (media / "standings" / str(tournament.pk)).exists()
    assert all(default_storage.exists(name) for name in kept)


@pytest.mark.django_db
@pytest.mark.audit_unlogged("names a file that is not on disk, as a lost media directory leaves")
def test_a_missing_file_is_named_rather_than_a_server_error(host_client, tournament, league):
    BadgeKind.objects.filter(tournament=tournament, key="mentor").update(
        artwork=f"badges/{tournament.pk}/mentor-gone.png"
    )
    StandingsTemplate.objects.create(
        tournament=tournament,
        filename="sheet.pdf",
        background=f"standings/{tournament.pk}/gone.png",
        digest="d",
        box=[5, 15, 90, 80],
    )

    sample = host_client.get(reverse("tournament:badge_sample", kwargs={"slug": tournament.slug}))
    artwork = host_client.get(
        reverse(
            "tournament:league_standings_pdf",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
        ),
        {"download": "artwork"},
    )

    assert (sample.status_code, sample.content.decode()) == (400, MISSING)
    assert artwork.status_code == 404


@pytest.mark.django_db
@pytest.mark.audit_unlogged("names a file that is not on disk, as a lost media directory leaves")
def test_check_media_lists_each_name_without_a_file(tournament):
    present = default_storage.save(f"badges/{tournament.pk}/committee-x.png", ContentFile(b"x"))
    kinds = BadgeKind.objects.filter(tournament=tournament)
    kinds.filter(key="committee").update(artwork=present)
    kinds.filter(key="mentor").update(artwork=f"badges/{tournament.pk}/mentor-gone.png")
    mentor = kinds.get(key="mentor")
    out = StringIO()

    with pytest.raises(CommandError, match=r"^1 file\(s\) missing\.$"):
        call_command("check_media", stdout=out)

    assert out.getvalue() == f"core.BadgeKind.artwork {mentor.pk}: {mentor.artwork.name}\n"
