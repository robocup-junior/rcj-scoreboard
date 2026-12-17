"""Accommodation (Shape 4, ``core.people.accommodation``): who confirms for which side, the beds
a block and the total allow, the order of the confirmations and the e-mail, when a decided
request is asked again, the proof of travel (its limits, who reads it, when it is deleted), the
checklist step, the Blocks tab and the copied setup."""

import datetime
import zoneinfo
from pathlib import Path

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from core.forms.accommodation import VolunteerAccommodationForm
from core.people.accommodation import (
    MAX_FILES,
    Ledger,
    Refused,
    confirm,
    confirm_side,
    decline,
    offered_nights,
    save_request,
    send_back,
    to_confirm,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode, Side
from core.people.checklist import checklist
from core.people.models import Person, PersonAvailability
from core.people.retention import blank_unretained_people
from core.people.service import give_role
from core.scopes import staff_snapshot
from core.setup.copy_tournament import copy_setup
from core.tests.factories import PersonFactory, RoleFactory, TournamentFactory, UserFactory
from core.tests.retract_helpers import signed_in

pytestmark = pytest.mark.django_db

State = AccommodationRequest.State


@pytest.fixture
def tour(public_tournament):
    public_tournament.accommodation_enabled = True
    public_tournament.accommodation_general_beds = 1
    public_tournament.save(update_fields=["accommodation_enabled", "accommodation_general_beds"])
    return public_tournament


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    return tmp_path


def _keys(tour):
    return [night.key for night in offered_nights(tour)]


def _accepted(tour, **fields):
    return PersonFactory(
        tournament=tour, status=Person.Status.APPROVED, user=UserFactory(), **fields
    )


def _ask(person, **fields):
    values = {
        "nights": _keys(person.tournament)[:1],
        "note": "",
        "arrival_at": None,
        "departure_at": None,
        "proof_link": "",
        "proof_note": "",
        "uploads": [],
        "remove": [],
    }
    return save_request(person, **(values | fields))


def _bed(person, **fields) -> AccommodationRequest:
    return _ask(person, **fields)[0]


def _in_group(tour, side):
    user = UserFactory()
    group = ApprovalGroup.objects.create(
        tournament=tour, name=f"Approvers {side}", kind=ApprovalGroup.Kind.APPROVERS, side=side
    )
    ApprovalGroupMember.objects.create(group=group, user=user)
    return user


def _upload(name="ticket.pdf", content=b"%PDF-1.4 ticket"):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


def _url(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


# --- who confirms -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "group_side", "enabled", "side"),
    [
        (ApprovalMode.REGULAR, Side.INTERNATIONAL, True, Side.LOCAL),
        (ApprovalMode.INTERNATIONAL, Side.INTERNATIONAL, True, Side.INTERNATIONAL),
        (ApprovalMode.INTERNATIONAL, Side.LOCAL, True, Side.LOCAL),
        (ApprovalMode.INTERNATIONAL, Side.INTERNATIONAL, False, None),
    ],
)
def test_an_approver_group_confirms_for_its_side_while_beds_are_offered(
    tour, mode, group_side, enabled, side
):
    tour.approval_mode, tour.accommodation_enabled = mode, enabled
    tour.save(update_fields=["approval_mode", "accommodation_enabled"])
    user = _in_group(tour, group_side)

    assert confirm_side(user, tour, staff_snapshot(user, tour)) == side


def test_whoever_manages_all_volunteers_is_the_loc_even_without_beds(tournament, host):
    assert confirm_side(host, tournament, staff_snapshot(host, tournament)) == Side.LOCAL


# --- beds -------------------------------------------------------------------------------------


def test_asked_and_confirmed_requests_hold_beds_and_a_declined_one_none(tour):
    tour.accommodation_general_beds = 5
    tour.save(update_fields=["accommodation_general_beds"])
    night = _keys(tour)[0]
    by = UserFactory()
    _bed(_accepted(tour))
    confirm(_bed(_accepted(tour)), side=Side.LOCAL, by=by)
    decline(_bed(_accepted(tour)), side=Side.LOCAL, by=by)

    ledger = Ledger(tour)

    assert (ledger.taken[None, night], ledger.total[night]) == (2, 2)


@pytest.mark.parametrize(
    ("side", "total", "refused"),
    [
        (Side.INTERNATIONAL, None, "Block Referees is full on"),
        (Side.LOCAL, None, None),  # the LOC is warned; the total of 2 still has a bed
        (Side.LOCAL, 1, "All beds are taken on"),
    ],
)
def test_a_full_block_stops_the_international_side_and_only_the_total_stops_the_loc(
    tour, side, total, refused
):
    tour.approval_mode, tour.accommodation_total_beds = ApprovalMode.INTERNATIONAL, total
    tour.save(update_fields=["approval_mode", "accommodation_total_beds"])
    block = AccommodationBlock.objects.create(tournament=tour, name="Referees", beds=1)
    role = RoleFactory(tournament=tour, accommodation_block=block)
    first, second = _accepted(tour), _accepted(tour)
    give_role(first, role)
    give_role(second, role)
    by = UserFactory()
    confirm(_bed(first), side=Side.LOCAL, by=by)
    bed = _bed(second)

    if refused:
        with pytest.raises(Refused, match=refused):
            confirm(bed, side=side, by=by)
        bed.refresh_from_db()
        assert bed.state == State.ASKED
    else:
        done = confirm(bed, side=side, by=by)
        assert done.final
        assert done.warning.startswith("Block Referees is full on")
        bed.refresh_from_db()
        assert (bed.state, bed.block) == (State.CONFIRMED, block)


def test_the_loc_confirms_after_the_international_side_and_only_that_sends_the_email(tour):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    person = _accepted(tour)
    bed = _bed(person)
    by = UserFactory()

    assert not confirm(bed, side=Side.INTERNATIONAL, by=by).final
    assert (bed.state, mail.outbox) == (State.CONFIRMED_INTERNATIONAL, [])
    assert (to_confirm([bed], Side.LOCAL), to_confirm([bed], Side.INTERNATIONAL)) == (1, 0)

    assert confirm(bed, side=Side.LOCAL, by=by).mailed
    confirm(bed, side=Side.LOCAL, by=by, nights=_keys(tour)[:2])  # a later change sends none
    with pytest.raises(Refused, match="Only the LOC can change it now"):
        send_back(bed, side=Side.INTERNATIONAL, by=by, note="Other nights")

    assert [(m.to, m.subject) for m in mail.outbox] == [
        ([person.user.email], f"Your bed is confirmed - {tour.name}")
    ]


# --- the volunteer's request ------------------------------------------------------------------


def test_the_nights_start_ticked_on_the_days_the_volunteer_can_help(tour):
    person = _accepted(tour)
    day = offered_nights(tour)[1].day
    tz = zoneinfo.ZoneInfo(tour.timezone)
    PersonAvailability.objects.create(
        person=person,
        starts_at=datetime.datetime.combine(day, datetime.time(9), tz),
        ends_at=datetime.datetime.combine(day, datetime.time(12), tz),
    )

    response = signed_in(person.user).get(_url(tour, "volunteer_accommodation"))

    assert response.context["form"]["nights"].initial == [day.isoformat()]


def _decided(person, state):
    bed = _bed(person, note="Late train")
    bed.state, bed.decided_by, bed.decision_note = state, UserFactory(), "Noted"
    bed.save()
    return Person.objects.get(pk=person.pk)


@pytest.mark.parametrize(
    ("state", "change", "reopened"),
    [
        (State.CONFIRMED, {"nights": "all"}, True),
        (State.CONFIRMED, {"arrival_at": "set"}, True),
        (State.CONFIRMED, {"note": "Vegan breakfast"}, False),
        (State.CONFIRMED, {"proof_link": "https://example.test/ticket"}, False),
        (State.DECLINED, {"nights": "all"}, True),
        (State.REWORK, {"note": "Changed"}, True),
        (State.ASKED, {"nights": "all"}, False),
    ],
)
def test_a_decided_request_is_asked_again_when_its_nights_or_times_change(
    tour, state, change, reopened
):
    person = _decided(_accepted(tour), state)
    values = {"note": "Late train"} | change
    if values.get("nights") == "all":
        values["nights"] = _keys(tour)
    if values.get("arrival_at") == "set":
        values["arrival_at"] = timezone.now()

    bed, said = _ask(person, **values)

    bed.refresh_from_db()
    assert said is reopened
    assert (bed.state, bed.decision_note) == ((State.ASKED, "") if reopened else (state, "Noted"))


def _form(tour, files, stored=None, remove=()):
    data = {"need_bed": "on", "nights": _keys(tour)[:1], "remove": [str(pk) for pk in remove]}
    return VolunteerAccommodationForm(
        data, MultiValueDict({"files": files}), tournament=tour, request=stored
    )


@pytest.mark.usefixtures("media")
@pytest.mark.parametrize(
    ("stored", "removed", "uploads", "valid"),
    [(0, 0, MAX_FILES, True), (0, 0, MAX_FILES + 1, False), (MAX_FILES, 1, 1, True)],
)
def test_a_request_holds_at_most_ten_files(tour, stored, removed, uploads, valid):
    bed = None
    if stored:
        bed = _bed(_accepted(tour), uploads=[_upload(f"{n}.pdf") for n in range(stored)])
    remove = list(bed.files.values_list("pk", flat=True)[:removed]) if bed else []

    form = _form(tour, [_upload(f"new{n}.pdf") for n in range(uploads)], bed, remove)

    assert form.is_valid() is valid


def test_a_file_over_the_size_limit_is_refused(tour, monkeypatch):
    monkeypatch.setattr("core.forms.accommodation.MAX_FILE_BYTES", 4)

    form = _form(tour, [_upload(content=b"12345")])

    assert not form.is_valid()
    assert form.errors["files"] == ["ticket.pdf: File is too large (max 50 MB)."]


@pytest.mark.usefixtures("media")
def test_a_volunteer_who_needs_no_bed_loses_the_request_and_its_files(
    tour, django_capture_on_commit_callbacks
):
    person = _accepted(tour)
    client = signed_in(person.user)
    url = _url(tour, "volunteer_accommodation")
    client.post(url, {"need_bed": "on", "nights": _keys(tour)[:1], "files": [_upload()]})
    stored = Path(ProofFile.objects.get().file.path)
    assert stored.exists()

    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, {"nights": _keys(tour)[:1]})

    assert not AccommodationRequest.objects.exists()
    assert not stored.exists()


@pytest.mark.usefixtures("media")
@pytest.mark.parametrize(("reader", "status"), [("owner", 200), ("loc", 200), ("other", 404)])
def test_a_proof_file_is_served_to_its_volunteer_and_the_confirmers_only(
    tour, host, reader, status
):
    owner = _accepted(tour)
    bed = _bed(owner, uploads=[_upload()])
    readers = {"owner": owner.user, "loc": host, "other": _accepted(tour).user}

    response = signed_in(readers[reader]).get(
        _url(tour, "accommodation_file", file_pk=bed.files.get().pk)
    )

    assert response.status_code == status
    if status == 200:
        assert b"".join(response.streaming_content) == b"%PDF-1.4 ticket"


@pytest.mark.usefixtures("media")
def test_the_archive_deletes_every_proof_and_the_unretained_notes_and_times(
    tour, django_capture_on_commit_callbacks
):
    arrival = timezone.now()
    retained = _accepted(tour, retain_data_at=timezone.now())
    unretained = _accepted(tour)
    files = []
    for person in (retained, unretained):
        bed = _bed(
            person,
            note="Late train",
            arrival_at=arrival,
            proof_link="https://example.test/ticket",
            uploads=[_upload()],
        )
        files.append(Path(bed.files.get().file.path))

    with django_capture_on_commit_callbacks(execute=True):
        blank_unretained_people(tour)

    assert not ProofFile.objects.exists()
    assert not any(path.exists() for path in files)
    rows = {
        r.person_id: (r.proof_link, r.note, r.arrival_at is not None, r.nights)
        for r in AccommodationRequest.objects.all()
    }
    night = _keys(tour)[:1]
    assert rows == {
        retained.pk: ("", "Late train", True, night),
        unretained.pk: ("", "", False, night),
    }


# --- the checklist ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "setup", "expected"),
    [
        (Person.Status.APPLIED, None, "waiting"),
        (Person.Status.APPROVED, None, "todo"),
        (Person.Status.APPROVED, {}, "todo"),  # asked, no proof yet
        (Person.Status.APPROVED, {"proof_link": "https://example.test/t"}, "waiting"),
        (Person.Status.APPROVED, State.CONFIRMED, "done"),
        (Person.Status.APPROVED, State.REWORK, "todo"),
        (Person.Status.APPROVED, State.DECLINED, "closed"),
    ],
)
def test_the_checklist_step_follows_the_request(tour, status, setup, expected):
    person = PersonFactory(tournament=tour, status=status, user=UserFactory())
    if isinstance(setup, dict):
        _bed(person, **setup)
    elif setup is not None:
        person = _decided(person, setup)

    steps = {row["step"].key: row["state"] for row in checklist(tour, person.user)}

    assert steps["accommodation"] == expected


def test_the_checklist_has_no_accommodation_step_without_beds(tournament):
    person = _accepted(tournament)

    assert "accommodation" not in {row["step"].key for row in checklist(tournament, person.user)}


# --- the Blocks tab ---------------------------------------------------------------------------


def _blocks_post(tour, blocks):
    data = {
        "accommodation_enabled": "on",
        "accommodation_general_beds": "3",
        "accommodation_total_beds": "",
        "blocks-TOTAL_FORMS": str(len(blocks)),
        "blocks-INITIAL_FORMS": str(sum(1 for b in blocks if "id" in b)),
        "blocks-MIN_NUM_FORMS": "0",
        "blocks-MAX_NUM_FORMS": "1000",
    }
    for index, block in enumerate(blocks):
        data.update({f"blocks-{index}-{key}": value for key, value in block.items()})
    return data


@pytest.mark.parametrize(
    ("names", "same_role"),
    [(["general"], False), (["Referees", "referees"], False), (["Referees", "Judges"], True)],
)
def test_blocks_need_their_own_names_and_a_role_sleeps_in_one(tour, host_client, names, same_role):
    role = RoleFactory(tournament=tour)
    blocks = [
        {"name": name, "beds": "2", **({"roles": [role.pk]} if same_role or not i else {})}
        for i, name in enumerate(names)
    ]

    response = host_client.post(_url(tour, "accommodation_blocks"), _blocks_post(tour, blocks))

    assert response.status_code == 200  # the form again, with the error
    assert not AccommodationBlock.objects.exists()


def test_saving_the_blocks_points_the_roles_and_a_deleted_block_frees_them(tour, host_client):
    referee, judge = RoleFactory(tournament=tour), RoleFactory(tournament=tour)
    url = _url(tour, "accommodation_blocks")
    host_client.post(
        url, _blocks_post(tour, [{"name": "Referees", "beds": "4", "roles": [referee.pk]}])
    )
    block = AccommodationBlock.objects.get()
    referee.refresh_from_db()
    assert (block.beds, referee.accommodation_block) == (4, block)

    host_client.post(
        url,
        _blocks_post(
            tour,
            [
                {"id": block.pk, "name": "Referees", "beds": "4", "DELETE": "on"},
                {"name": "Judges", "beds": "2", "roles": [judge.pk]},
            ],
        ),
    )

    referee.refresh_from_db()
    judge.refresh_from_db()
    assert referee.accommodation_block is None
    assert judge.accommodation_block.name == "Judges"
    tour.refresh_from_db()
    assert tour.accommodation_general_beds == 3


def test_the_copied_setup_has_the_blocks_and_their_roles_but_no_request(tour):
    block = AccommodationBlock.objects.create(tournament=tour, name="Referees", beds=6)
    role = RoleFactory(tournament=tour, name="Referee", accommodation_block=block)
    give_role(person := _accepted(tour), role)
    _bed(person)
    target = TournamentFactory(slug="next")

    copy_setup(tour, target)

    [copied] = AccommodationBlock.objects.filter(tournament=target)
    assert (copied.name, copied.beds) == ("Referees", 6)
    assert target.roles.get(name="Referee").accommodation_block == copied
    assert not AccommodationRequest.objects.filter(person__tournament=target).exists()
    target.refresh_from_db()
    assert not target.accommodation_enabled
