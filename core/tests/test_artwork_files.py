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


def test_new_names_are_unique_and_belong_to_their_tournament_only_and_other_names_are_not():
    kind, template = BadgeKind(tournament_id=7, key="press"), StandingsTemplate(tournament_id=7)
    names = {
        badge_path(kind, "artwork.png"),
        badge_path(kind, "artwork.png"),
        badge_path(kind, "original.PDF"),
        standings_path(template, "original.jpg"),
    }
    assert len(names) == 4
    assert all(owned(name, 7) and not owned(name, 70) for name in names)
    for other in (
        "badges/7/../8/press.png",
        "badges/7/sub/press.png",
        "/badges/7/press.png",
        "uploads/7/press.png",
        "badges/7/press.svg",
        None,
    ):
        assert not owned(other, 7), other


@pytest.mark.django_db
def test_a_file_downloads_as_an_attachment_and_only_for_its_own_tournament(host_client, tournament):
    path = badge_path(BadgeKind(tournament=tournament, key="press"), "original.pdf")
    name = default_storage.save(path, ContentFile(b"%PDF-1.7 <script>"))

    response = host_client.get(_download_url(tournament, name))

    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"] == f'attachment; filename="{PurePosixPath(name).name}"'
    assert response["X-Content-Type-Options"] == "nosniff"
    assert b"".join(response.streaming_content) == b"%PDF-1.7 <script>"

    # Another tournament's file and a missing one are both not found.
    other = TournamentFactory()
    theirs = default_storage.save(f"badges/{other.pk}/press-gone.png", ContentFile(b"png"))
    assert host_client.get(_download_url(tournament, theirs)).status_code == 404
    missing = f"badges/{tournament.pk}/press-gone.png"
    assert host_client.get(_download_url(tournament, missing)).status_code == 404


@pytest.mark.django_db
def test_changed_artwork_keeps_the_old_file_and_activity_links_it(host_client, tournament):
    create = reverse("tournament:badge_kind_create", kwargs={"slug": tournament.slug})
    host_client.post(create, {"name": "Press", "artwork_file": _png_upload("red")})
    kind = tournament.badge_kinds.get(name="Press")
    edit = reverse("tournament:badge_kind_edit", kwargs={"slug": tournament.slug, "pk": kind.pk})
    activity = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    for form in (
        {"name": "Press", "artwork_file": _png_upload("blue")},  # replace
        {"name": "Press", "remove_artwork": "on"},  # remove
    ):
        kind.refresh_from_db()
        old = kind.artwork.name

        host_client.post(edit, form)

        kind.refresh_from_db()
        assert kind.artwork.name != old
        assert default_storage.exists(old)
        assert LogEntry.objects.get_for_object(kind).latest("pk").changes_dict["artwork"][0] == old
        page = host_client.get(activity)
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
def test_a_missing_file_is_named_and_check_media_lists_each_name_without_a_file(
    host_client, tournament, league
):
    present = default_storage.save(f"badges/{tournament.pk}/committee-x.png", ContentFile(b"x"))
    kinds = BadgeKind.objects.filter(tournament=tournament)
    kinds.filter(key="mentor").update(artwork=f"badges/{tournament.pk}/mentor-gone.png")
    mentor = kinds.get(key="mentor")
    StandingsTemplate.objects.create(
        tournament=tournament,
        filename="sheet.pdf",
        background=f"standings/{tournament.pk}/gone.png",
        digest="d",
        box=[5, 15, 90, 80],
    )

    # A missing file is named rather than a server error.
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

    kinds.filter(key="committee").update(artwork=present)  # not an image: only check_media reads it
    out = StringIO()

    with pytest.raises(CommandError, match=r"^2 file\(s\) missing\.$"):
        call_command("check_media", stdout=out)

    template = StandingsTemplate.objects.get(tournament=tournament)
    assert sorted(out.getvalue().splitlines()) == sorted(
        [
            f"core.BadgeKind.artwork {mentor.pk}: {mentor.artwork.name}",
            f"core.StandingsTemplate.background {template.pk}: {template.background.name}",
        ]
    )
