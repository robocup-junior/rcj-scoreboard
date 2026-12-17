"""Accommodation (Shape 4, ``core.people.accommodation``): who confirms for which side, the beds
the blocks (nested, one the default) and the total allow, the order of the confirmations and the
e-mail, the nights offered and first ticked, the confirmed nights, when a decided request is
asked again, the proof of travel (its limits, who reads it, when it is deleted), the checklist
step, the Blocks tab and the copied setup."""

import datetime
import zoneinfo
from pathlib import Path

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from core.forms.accommodation import VolunteerAccommodationForm
from core.forms.volunteer import VolunteerRoleForm
from core.people.accommodation import (
    MAX_FILES,
    Ledger,
    Refused,
    confirm,
    confirm_side,
    decline,
    offered_nights,
    prefilled_nights,
    save_request,
    send_back,
    to_confirm,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode, Side
from core.people.availability import check_window_in_tournament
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
    """Beds offered, one default block of one bed per night."""
    public_tournament.accommodation_enabled = True
    public_tournament.save(update_fields=["accommodation_enabled"])
    AccommodationBlock.objects.create(
        tournament=public_tournament, name="Everyone else", beds=1, is_default=True
    )
    return public_tournament


@pytest.fixture
def everyone(tour):
    return AccommodationBlock.objects.get(tournament=tour, is_default=True)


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


def _day(tour, offset):
    return tour.start_date + datetime.timedelta(days=offset)


def _keys_at(tour, *offsets):
    return [_day(tour, offset).isoformat() for offset in offsets]


def _member(tour, role):
    person = _accepted(tour)
    give_role(person, role)
    return person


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


def test_asked_and_confirmed_requests_hold_beds_in_the_default_block_and_a_declined_one_none(
    tour, everyone
):
    everyone.beds = 5
    everyone.save()
    night = _keys(tour)[0]
    by = UserFactory()
    _bed(_accepted(tour))
    confirm(_bed(_accepted(tour)), side=Side.LOCAL, by=by)
    decline(_bed(_accepted(tour)), side=Side.LOCAL, by=by)

    ledger = Ledger(tour)

    assert (ledger.taken[everyone.pk, night], ledger.total[night]) == (2, 2)


def _soccer(tour):
    """Soccer (2 beds) holds Referees (no beds of its own) and Field (2 beds); two referees
    hold Soccer's beds on the first night, and a field volunteer asks for that night."""
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=2)
    referees = AccommodationBlock.objects.create(tournament=tour, name="Referees", parent=soccer)
    field = AccommodationBlock.objects.create(tournament=tour, name="Field", beds=2, parent=soccer)
    referee = RoleFactory(tournament=tour, accommodation_block=referees)
    by = UserFactory()
    for _ in range(2):
        confirm(_bed(_member(tour, referee)), side=Side.LOCAL, by=by)
    bed = _bed(_member(tour, RoleFactory(tournament=tour, accommodation_block=field)))
    return soccer, field, bed


@pytest.mark.parametrize(
    ("side", "total", "refused"),
    [
        (Side.INTERNATIONAL, None, "Block Soccer is full on"),
        (Side.LOCAL, None, None),  # warned; the top-level blocks add up to 3 beds
        (Side.LOCAL, 2, "All beds are taken on"),
        (Side.INTERNATIONAL, 2, "Block Soccer is full on"),
    ],
)
def test_a_full_block_around_stops_the_international_side_and_only_the_total_stops_the_loc(
    tour, side, total, refused
):
    tour.approval_mode, tour.accommodation_total_beds = ApprovalMode.INTERNATIONAL, total
    tour.save(update_fields=["approval_mode", "accommodation_total_beds"])
    soccer, field, bed = _soccer(tour)

    if refused:
        with pytest.raises(Refused, match=refused):
            confirm(bed, side=side, by=UserFactory())
        bed.refresh_from_db()
        assert bed.state == State.ASKED
        return
    done = confirm(bed, side=side, by=UserFactory())

    assert done.final
    assert done.warning.startswith("Block Soccer is full on")
    assert "(3 of 2, 1 bed over)" in done.warning
    bed.refresh_from_db()
    assert (bed.state, bed.block) == (State.CONFIRMED, field)
    assert Ledger(tour).taken[soccer.pk, _keys(tour)[0]] == 3


def test_the_loc_confirms_after_the_international_side_and_only_that_sends_the_email(tour):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    person = _accepted(tour)
    bed = _bed(person)
    by = UserFactory()

    assert not confirm(bed, side=Side.INTERNATIONAL, by=by).final
    assert (bed.state, mail.outbox) == (State.CONFIRMED_INTERNATIONAL, [])
    ledger = Ledger(tour)
    assert (to_confirm(ledger, Side.LOCAL), to_confirm(ledger, Side.INTERNATIONAL)) == (1, 0)

    assert confirm(bed, side=Side.LOCAL, by=by).mailed
    confirm(bed, side=Side.LOCAL, by=by, nights=_keys(tour)[:2])  # a later change sends none
    with pytest.raises(Refused, match="Only the LOC can change it now"):
        send_back(bed, side=Side.INTERNATIONAL, by=by, note="Other nights")

    assert [(m.to, m.subject) for m in mail.outbox] == [
        ([person.user.email], f"Your bed is confirmed - {tour.name}")
    ]


@pytest.mark.parametrize(
    ("mode", "first", "waits"),
    [
        (ApprovalMode.INTERNATIONAL, True, True),
        (ApprovalMode.INTERNATIONAL, False, False),
        (ApprovalMode.REGULAR, True, False),  # one side only: the setting does nothing
    ],
)
def test_a_role_can_have_the_international_side_confirm_its_beds_before_the_loc(
    tour, mode, first, waits
):
    tour.approval_mode = mode
    tour.save(update_fields=["approval_mode"])
    role = RoleFactory(tournament=tour, beds_international_first=first)
    bed = _bed(_member(tour, role))
    by = UserFactory()

    ledger = Ledger(tour)
    assert to_confirm(ledger, Side.LOCAL) == (0 if waits else 1)
    if waits:
        with pytest.raises(Refused, match="The international side confirms this bed first"):
            confirm(bed, side=Side.LOCAL, by=by)
        assert not confirm(bed, side=Side.INTERNATIONAL, by=by).final
        assert to_confirm(Ledger(tour), Side.LOCAL) == 1
    assert confirm(bed, side=Side.LOCAL, by=by).final
    decline(bed, side=Side.LOCAL, by=by)  # the LOC can always decline


@pytest.mark.parametrize(
    ("mode", "shown"), [(ApprovalMode.INTERNATIONAL, True), (ApprovalMode.REGULAR, False)]
)
def test_the_role_form_offers_international_first_only_with_two_sides(tour, mode, shown):
    tour.approval_mode = mode
    tour.save(update_fields=["approval_mode"])

    assert ("beds_international_first" in VolunteerRoleForm(tournament=tour).fields) is shown


def test_the_loc_confirms_other_nights_than_asked_and_only_those_hold_beds(tour, everyone):
    person = _accepted(tour)
    asked = _keys(tour)[:2]
    bed = _bed(person, nights=asked)

    confirm(bed, side=Side.LOCAL, by=UserFactory(), nights=asked[:1])

    bed.refresh_from_db()
    assert (bed.nights, bed.confirmed_nights) == (asked, asked[:1])
    ledger = Ledger(tour)
    assert [ledger.taken[everyone.pk, night] for night in asked] == [1, 0]
    changes = LogEntry.objects.get_for_object(bed).latest("timestamp").changes_dict
    assert asked[0] in str(changes["confirmed_nights"])  # unmasked: beds are counted by night
    assert "redacted" not in str(changes["confirmed_nights"])

    bed, reopened = _ask(person, nights=_keys(tour)[1:2])

    assert reopened
    assert (bed.state, bed.confirmed_nights) == (State.ASKED, [])


# --- the volunteer's request ------------------------------------------------------------------


@pytest.mark.parametrize(("before", "after", "first", "last"), [(0, 0, -1, 2), (2, 1, -3, 3)])
def test_the_nights_run_from_the_night_before_the_first_day_volunteers_help_to_the_last(
    tour, before, after, first, last
):
    tour.availability_days_before, tour.availability_days_after = before, after
    tour.save(update_fields=["availability_days_before", "availability_days_after"])

    assert _keys(tour) == _keys_at(tour, *range(first, last + 1))


@pytest.mark.parametrize(
    ("days", "nights"),
    [
        ((0, 1, 2), (-1, 0, 1)),  # the night before, the nights between, home after the last
        ((-1, 0, 2, 3), (-2, -1, 1, 2)),  # two runs of days
        ((2,), (1,)),
    ],
)
def test_the_nights_start_ticked_from_the_days_the_volunteer_can_help(tour, days, nights):
    tour.availability_days_before = tour.availability_days_after = 1
    tour.save(update_fields=["availability_days_before", "availability_days_after"])
    person = _accepted(tour)
    tz = zoneinfo.ZoneInfo(tour.timezone)
    for offset in days:
        day = _day(tour, offset)
        PersonAvailability.objects.create(
            person=person,
            starts_at=datetime.datetime.combine(day, datetime.time(9), tz),
            ends_at=datetime.datetime.combine(day, datetime.time(12), tz),
        )

    assert prefilled_nights(person) == _keys_at(tour, *nights)


@pytest.mark.parametrize(("before", "valid"), [(0, False), (1, True)])
def test_volunteers_can_help_on_the_days_before_the_tournament_the_organizer_adds(
    tour, before, valid
):
    tour.availability_days_before = before
    tour.save(update_fields=["availability_days_before"])
    tz = zoneinfo.ZoneInfo(tour.timezone)
    day = _day(tour, -1)
    window = (
        datetime.datetime.combine(day, datetime.time(9), tz),
        datetime.datetime.combine(day, datetime.time(12), tz),
    )

    if valid:
        check_window_in_tournament(tour, *window)
    else:
        with pytest.raises(ValidationError):
            check_window_in_tournament(tour, *window)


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


def _blocks_post(blocks):
    data = {
        "accommodation_enabled": "on",
        "accommodation_total_beds": "",
        "blocks-TOTAL_FORMS": str(len(blocks)),
        "blocks-INITIAL_FORMS": str(sum(1 for b in blocks if "id" in b)),
        "blocks-MIN_NUM_FORMS": "0",
        "blocks-MAX_NUM_FORMS": "1000",
    }
    for index, block in enumerate(blocks):
        data.update({f"blocks-{index}-{key}": value for key, value in block.items()})
    return data


def _row(block, **changes):
    row = {
        "id": block.pk,
        "name": block.name,
        "beds": "" if block.beds is None else block.beds,
        "roles": list(block.roles.values_list("pk", flat=True)),
    }
    if block.parent_id:
        row["parent"] = block.parent_id
    if block.is_default:
        row["is_default"] = "on"
    return row | changes


def _setup(tour):
    return sorted(
        AccommodationBlock.objects.filter(tournament=tour).values_list(
            "name", "beds", "parent__name", "is_default"
        ),
        key=lambda row: row[0],
    )


@pytest.mark.parametrize(
    "case",
    [
        "same name",
        "role twice",
        "top level without beds",
        "more beds than around",
        "inside itself",
        "parent deleted",
        "two defaults",
        "no default",
    ],
)
def test_the_blocks_are_refused_unless_they_make_one_tree_with_one_default(
    tour, host_client, everyone, case
):
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=4)
    field = AccommodationBlock.objects.create(tournament=tour, name="Field", beds=2, parent=soccer)
    role = RoleFactory(tournament=tour)
    rows = {"everyone": _row(everyone), "soccer": _row(soccer), "field": _row(field)}
    rows |= {
        "same name": {"field": _row(field, name="soccer")},
        "role twice": {
            "soccer": _row(soccer, roles=[role.pk]),
            "field": _row(field, roles=[role.pk]),
        },
        "top level without beds": {"soccer": _row(soccer, beds="")},
        "more beds than around": {"field": _row(field, beds="5")},
        "inside itself": {"soccer": _row(soccer, parent=field.pk)},
        "parent deleted": {"soccer": _row(soccer, DELETE="on")},
        "two defaults": {"soccer": _row(soccer, is_default="on")},
        "no default": {"everyone": _row(everyone, is_default="")},
    }[case]
    before = _setup(tour)

    response = host_client.post(_url(tour, "accommodation_blocks"), _blocks_post(rows.values()))

    assert response.status_code == 200  # the form again, with the error
    assert _setup(tour) == before


def test_a_single_block_is_the_default_and_a_new_block_can_start_inside_another(
    public_tournament, host_client
):
    url = _url(public_tournament, "accommodation_blocks")

    host_client.post(url, _blocks_post([{"name": "Everyone", "beds": "4"}]))

    block = AccommodationBlock.objects.get()
    assert block.is_default
    form = host_client.get(f"{url}?inside={block.pk}").context["formset"].forms[-1]
    assert str(form["parent"].value()) == str(block.pk)


def test_saving_the_blocks_points_the_roles_and_a_deleted_block_hands_on_its_beds(
    tour, host_client, everyone
):
    referee, judge = RoleFactory(tournament=tour), RoleFactory(tournament=tour)
    url = _url(tour, "accommodation_blocks")
    host_client.post(
        url,
        _blocks_post(
            [
                _row(everyone),
                {"name": "Soccer", "beds": "4"},
                {"name": "Judges", "beds": "2", "roles": [judge.pk]},
            ]
        ),
    )
    soccer = AccommodationBlock.objects.get(name="Soccer")
    host_client.post(
        url,
        _blocks_post(
            [
                *(_row(block) for block in AccommodationBlock.objects.order_by("pk")),
                {"name": "Referees", "beds": "", "parent": soccer.pk, "roles": [referee.pk]},
            ]
        ),
    )
    referees = AccommodationBlock.objects.get(name="Referees")
    referee.refresh_from_db()
    assert (referees.parent, referee.accommodation_block) == (soccer, referees)
    by = UserFactory()
    refereeing, judging = _bed(_member(tour, referee)), _bed(_member(tour, judge))
    confirm(refereeing, side=Side.LOCAL, by=by)
    confirm(judging, side=Side.LOCAL, by=by)
    judges = judging.block

    host_client.post(
        url,
        _blocks_post(
            [
                _row(everyone),
                _row(soccer),
                _row(judges, DELETE="on"),
                _row(referees, DELETE="on"),
            ]
        ),
    )

    refereeing.refresh_from_db()
    judging.refresh_from_db()
    assert (refereeing.block, judging.block) == (soccer, everyone)  # around it, else the default
    referee.refresh_from_db()
    assert referee.accommodation_block is None


def test_the_copied_setup_has_the_blocks_and_their_roles_but_no_request(tour):
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=6)
    block = AccommodationBlock.objects.create(tournament=tour, name="Referees", parent=soccer)
    role = RoleFactory(
        tournament=tour, name="Referee", accommodation_block=block, beds_international_first=True
    )
    _bed(_member(tour, role))
    target = TournamentFactory(slug="next")

    copy_setup(tour, target)

    copied = AccommodationBlock.objects.filter(tournament=target)
    assert _setup(target) == _setup(tour)
    referee = target.roles.get(name="Referee")
    assert referee.accommodation_block == copied.get(name="Referees")
    assert referee.beds_international_first
    assert not AccommodationRequest.objects.filter(person__tournament=target).exists()
    target.refresh_from_db()
    assert not target.accommodation_enabled
