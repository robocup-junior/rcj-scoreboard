"""Institutions and teams: who confirms a team, and the letter of intent."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from regional import institutions
from regional.forms.institutions import SCAN_MAX_BYTES, ScanForm
from regional.tests.factories import InstitutionFactory, StandInTeamFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(("own", "confirmed"), [(False, False), (True, True)])
def test_only_its_own_institution_confirms_a_team(client, own, confirmed):
    team = StandInTeamFactory(confirmed_at=None)
    other = InstitutionFactory(region=team.region)
    client.force_login(team.institution.account if own else other.account)

    client.post(reverse("regional:team_confirm", args=[team.region.slug, team.pk]))

    team.refresh_from_db()
    assert bool(team.confirmed_at) is confirmed


def test_signing_a_letter_records_who_signed_and_when():
    institution = InstitutionFactory(letter_signed_at=None)

    institutions.sign_letter(institution, institution.account)

    institution.refresh_from_db()
    assert institution.letter_signed_by == institution.account
    assert institution.letter_signed_at is not None


@pytest.mark.parametrize(
    ("name", "content_type", "size", "valid"),
    [
        ("letter.pdf", "application/pdf", 10, True),
        ("letter.exe", "application/pdf", 10, False),
        ("letter.pdf", "text/html", 10, False),
        ("letter.png", "image/png", SCAN_MAX_BYTES + 1, False),
    ],
)
def test_a_scan_must_be_a_small_pdf_or_image(name, content_type, size, valid):
    scan = SimpleUploadedFile(name, b"x" * size, content_type=content_type)

    assert ScanForm({}, {"scan": scan}).is_valid() is valid
