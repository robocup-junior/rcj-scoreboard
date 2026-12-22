"""Copied badge kinds and standings template take their own copies of the artwork files."""

import pytest
from django.core.files.base import ContentFile

from core.artwork_files import owned, read
from core.models import BadgeKind, StandingsTemplate
from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def _save_with_artwork(kind, png, pdf):
    kind.artwork.save("artwork.png", ContentFile(png), save=False)
    kind.artwork_original.save("original.pdf", ContentFile(pdf), save=False)
    kind.artwork_name = "art.pdf"
    kind.save()


def test_badge_kinds_and_the_standings_template_copy_with_files_of_their_own():
    source, target = TournamentFactory(), TournamentFactory()
    committee = source.badge_kinds.get(key="committee")
    committee.name = "Organisers"
    _save_with_artwork(committee, b"committee png", b"committee pdf")
    press = BadgeKind(tournament=source, key="press", name="Press", colour="#ff00ff", order=9)
    _save_with_artwork(press, b"press png", b"press pdf")
    sheet = StandingsTemplate(tournament=source, filename="sheet.pdf", digest="d", box=[1, 2, 3, 4])
    sheet.background.save("artwork.png", ContentFile(b"sheet png"), save=False)
    sheet.original.save("original.pdf", ContentFile(b"sheet pdf"), save=False)
    sheet.save()

    report = copy_setup(source, target)

    copies = {kind.key: kind for kind in target.badge_kinds.all()}
    assert set(copies) == {"committee", "participant", "mentor", "volunteer", "press"}
    assert (copies["committee"].name, copies["press"].colour) == ("Organisers", "#ff00ff")
    for key in ("committee", "press"):
        copy = copies[key]
        assert owned(copy.artwork.name, target.pk) and owned(copy.artwork_original.name, target.pk)
        assert (read(copy.artwork), read(copy.artwork_original)) == (
            f"{key} png".encode(),
            f"{key} pdf".encode(),
        )
    copied = StandingsTemplate.objects.get(tournament=target)
    assert owned(copied.background.name, target.pk) and owned(copied.original.name, target.pk)
    assert (read(copied.background), read(copied.original), copied.box) == (
        b"sheet png",
        b"sheet pdf",
        [1, 2, 3, 4],
    )
    assert (report.counts["badge kinds"], report.counts["standings template"]) == (5, 1)


@pytest.mark.audit_unlogged("names a file that is not on disk, as a lost media directory leaves")
def test_artwork_whose_file_is_missing_is_left_out_and_reported():
    source, target = TournamentFactory(), TournamentFactory()
    mentor = source.badge_kinds.get(key="mentor")
    BadgeKind.objects.filter(pk=mentor.pk).update(
        artwork=f"badges/{source.pk}/mentor-gone.png", artwork_name="mentor.png"
    )
    StandingsTemplate.objects.create(
        tournament=source,
        filename="sheet.pdf",
        background=f"standings/{source.pk}/gone.png",
        digest="d",
        box=[1, 2, 3, 4],
    )

    report = copy_setup(source, target)

    copy = target.badge_kinds.get(key="mentor")
    assert (copy.artwork.name, copy.artwork_name) == ("", "")
    assert not StandingsTemplate.objects.filter(tournament=target).exists()
    assert {
        f"the artwork of the badge kind {mentor.name} (file missing)",
        "the standings template (file missing)",
    } <= set(report.dropped)


def test_built_in_kinds_whose_names_were_swapped_copy_with_their_names():
    source, target = TournamentFactory(), TournamentFactory()
    kinds = {kind.key: kind for kind in source.badge_kinds.all()}
    mentor, volunteer = kinds["mentor"].name, kinds["volunteer"].name
    kinds["mentor"].name = "Swap"
    kinds["mentor"].save()
    kinds["volunteer"].name = mentor
    kinds["volunteer"].save()
    kinds["mentor"].name = volunteer
    kinds["mentor"].save()

    copy_setup(source, target)

    names = dict(target.badge_kinds.values_list("key", "name"))
    assert (names["mentor"], names["volunteer"]) == (volunteer, mentor)


def test_swapped_kinds_park_under_a_name_no_custom_kind_holds():
    source, target = TournamentFactory(), TournamentFactory()
    kinds = {kind.key: kind for kind in source.badge_kinds.all()}
    mentor, volunteer = kinds["mentor"].name, kinds["volunteer"].name
    kinds["mentor"].name = "Swap"
    kinds["mentor"].save()
    kinds["volunteer"].name = mentor
    kinds["volunteer"].save()
    kinds["mentor"].name = volunteer
    kinds["mentor"].save()
    for key in ("mentor", "volunteer"):
        BadgeKind.objects.create(tournament=source, key=f"custom-{key}", name=f"~{key}")

    copy_setup(source, target)

    names = dict(target.badge_kinds.values_list("key", "name"))
    assert (names["mentor"], names["volunteer"]) == (volunteer, mentor)
    assert (names["custom-mentor"], names["custom-volunteer"]) == ("~mentor", "~volunteer")
