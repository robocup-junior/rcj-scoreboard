"""The last maintenance step before running the pre-accommodation release."""

from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.tests.factories import PersonFactory, UserFactory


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


@pytest.mark.sweep
@pytest.mark.django_db
@pytest.mark.skipif(connection.vendor != "postgresql", reason="Production PostgreSQL constraints")
def test_previous_app_can_delete_a_confirmer_volunteer_and_tournament(tournament):
    old = MigrationExecutor(connection).loader.project_state([("core", "0011_registration")]).apps
    staff = UserFactory()
    block = AccommodationBlock.objects.create(tournament=tournament, name="Beds")
    person = PersonFactory(tournament=tournament, accommodation_block=block)
    booking = AccommodationRequest.objects.create(
        person=person, block=block, decided_by=staff, international_by=staff, changed_by=staff
    )
    old.get_model(staff._meta.label).objects.filter(pk=staff.pk).delete()
    booking.refresh_from_db()
    assert (booking.decided_by_id, booking.international_by_id, booking.changed_by_id) == (
        None,
        None,
        None,
    )
    old.get_model("core", "Person").objects.filter(pk=person.pk).delete()
    assert not AccommodationRequest.objects.filter(pk=booking.pk).exists()
    assert AccommodationBlock.objects.filter(pk=block.pk).exists()
    old.get_model("core", "Tournament").objects.filter(pk=tournament.pk).delete()
    assert not AccommodationBlock.objects.filter(pk=block.pk).exists()
