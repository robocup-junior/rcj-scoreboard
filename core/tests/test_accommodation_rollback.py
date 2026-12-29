"""The last maintenance step before running the pre-accommodation release."""

from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError

from core.people.accommodation_models import AccommodationRequest, ProofFile
from core.tests.factories import PersonFactory


@pytest.mark.django_db(transaction=True)
def test_rollback_removes_travel_evidence_but_keeps_the_booking(tournament, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    booking = AccommodationRequest.objects.create(
        person=PersonFactory(tournament=tournament),
        proof_link="https://example.test/ticket",
        proof_note="private password",
        state=AccommodationRequest.State.CONFIRMED,
        confirmed_nights=["2027-04-08"],
    )
    ticket = ProofFile.objects.create(
        request=booking, file=SimpleUploadedFile("ticket.pdf", b"%PDF-1.4 ticket")
    )
    path = Path(ticket.file.path)
    orphan = path.with_name("1" * 32 + "-lost.pdf")
    orphan.write_bytes(b"orphaned ticket")
    unrelated = tmp_path / "other.pdf"
    unrelated.write_bytes(b"keep")

    settings.MEDIA_ROOT = tmp_path / "unmounted"
    with pytest.raises(CommandError, match="media volume"):
        call_command("prepare_accommodation_rollback", "--apply")
    settings.MEDIA_ROOT = tmp_path
    call_command("prepare_accommodation_rollback")
    assert path.exists() and orphan.exists() and ProofFile.objects.filter(pk=ticket.pk).exists()
    call_command("prepare_accommodation_rollback", "--apply")
    call_command("prepare_accommodation_rollback", "--apply")
    booking.refresh_from_db()
    assert not path.exists() and not orphan.exists() and not booking.files.exists()
    assert unrelated.read_bytes() == b"keep"
    assert (booking.proof_link, booking.proof_note) == ("", "")
    assert booking.state == AccommodationRequest.State.CONFIRMED
    assert booking.confirmed_nights == ["2027-04-08"]
