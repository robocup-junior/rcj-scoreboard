"""Accommodation (Shape 4, ``core.people.accommodation``): who confirms for which side, the beds
the blocks (nested, one the default) and the total allow and the LOC's yes to more, the two
confirmations in either order and the e-mail, the block picked on acceptance (and the LOC's
to-do when a role change leaves it matching no role), the nights offered
and first ticked, the confirmed nights, when a decided request is asked again, the proof of
travel (its limits, who reads it, when it is deleted), the checklist step, the Blocks tab and
the copied setup."""

import datetime
import zoneinfo
from importlib import import_module
from pathlib import Path

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.operations import AddField
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from core.forms.accommodation import VolunteerAccommodationForm
from core.forms.roles import VolunteerRoleForm
from core.models import OutboundEmail, Tournament
from core.people.accommodation import (
    MAX_FILES,
    confirm_side,
    night_label,
    offered_nights,
    prefilled_nights,
    save_request,
)
from core.people.accommodation_beds import (
    ROLE_BLOCK,
    Ledger,
    set_block,
    to_confirm,
)
from core.people.accommodation_decisions import (
    NeedsConfirm,
    Refused,
    confirm,
    decline,
    send_back,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode, Side
from core.people.availability import check_window_in_tournament
from core.people.checklist import checklist
from core.people.models import Person, PersonAvailability, Role
from core.people.retention import blank_unretained_people
from core.people.service import give_role, permission_role, referee_role, take_role
from core.scopes import staff_snapshot
from core.setup.copy_tournament import copy_setup
from core.setup.todo import TodoContext, tournament_todo
from core.tests.factories import (
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
)
from core.tests.person_page_helpers import post_person_page
from core.tests.retract_helpers import signed_in
from tests.helpers import decide_data, race_writes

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


@pytest.mark.sweep  # every line it runs is covered by the other accommodation tests
def test_an_approver_group_confirms_for_its_side_while_beds_are_offered(tour):
    users = {side: _in_group(tour, side) for side in (Side.INTERNATIONAL, Side.LOCAL)}
    for mode, group_side, enabled, side in (
        (ApprovalMode.REGULAR, Side.INTERNATIONAL, True, Side.LOCAL),
        (ApprovalMode.INTERNATIONAL, Side.INTERNATIONAL, True, Side.INTERNATIONAL),
        (ApprovalMode.INTERNATIONAL, Side.LOCAL, True, Side.LOCAL),
        (ApprovalMode.INTERNATIONAL, Side.INTERNATIONAL, False, None),
    ):
        tour.approval_mode, tour.accommodation_enabled = mode, enabled
        tour.save(update_fields=["approval_mode", "accommodation_enabled"])
        user = users[group_side]
        assert confirm_side(user, tour, staff_snapshot(user, tour)) == side, (mode, enabled)


@pytest.mark.sweep  # every line it runs is covered by the other accommodation tests
def test_whoever_manages_all_volunteers_is_the_loc_even_without_beds(tournament, host):
    assert confirm_side(host, tournament, staff_snapshot(host, tournament)) == Side.LOCAL


# --- beds -------------------------------------------------------------------------------------


def test_only_confirmed_requests_hold_beds_and_one_sides_yes_is_enough(tour, everyone):
    everyone.beds = 5
    everyone.save()
    night = _keys(tour)[0]
    by = UserFactory()
    for mode, held in ((ApprovalMode.REGULAR, 1), (ApprovalMode.INTERNATIONAL, 2)):
        AccommodationRequest.objects.all().delete()
        tour.approval_mode = mode
        tour.save(update_fields=["approval_mode"])
        _bed(_accepted(tour))
        confirm(_bed(_accepted(tour)), side=Side.LOCAL, by=by)
        decline(_bed(_accepted(tour)), side=Side.LOCAL, by=by)
        send_back(_bed(_accepted(tour)), side=Side.LOCAL, by=by, note="Other nights")
        if mode == ApprovalMode.INTERNATIONAL:
            confirm(_bed(_accepted(tour)), side=Side.INTERNATIONAL, by=by)

        ledger = Ledger(tour)

        assert (ledger.taken[everyone.pk, night], ledger.taken[None, night]) == (held, held), mode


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


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("side", "total", "over"),
    [
        (Side.INTERNATIONAL, None, ["Soccer"]),
        (Side.LOCAL, 2, ["Soccer", "Total"]),
    ],
)
def test_only_the_loc_confirms_more_beds_than_there_are_and_only_after_it_said_yes(
    tour, side, total, over
):
    tour.approval_mode, tour.accommodation_total_beds = ApprovalMode.INTERNATIONAL, total
    tour.save(update_fields=["approval_mode", "accommodation_total_beds"])
    soccer, field, bed = _soccer(tour)
    night = _keys(tour)[0]
    lines = [f"{name}, {night_label(night)}: 1 bed over (3 of 2)" for name in over]
    by = UserFactory()

    if side == Side.INTERNATIONAL:
        with pytest.raises(Refused, match="Only the LOC can confirm more beds than there are"):
            confirm(bed, side=side, by=by, override="; ".join(lines))
    else:
        with pytest.raises(NeedsConfirm) as asked:
            confirm(bed, side=side, by=by, override=lines[0] if len(lines) > 1 else "")
        assert asked.value.lines == lines
    bed.refresh_from_db()
    assert bed.state == State.ASKED
    if side == Side.LOCAL:
        confirm(bed, side=side, by=by, override=asked.value.text)
        bed.refresh_from_db()
        assert (bed.state, bed.block) == (State.CONFIRMED_LOCAL, field)
        assert Ledger(tour).taken[soccer.pk, night] == 3


@pytest.mark.sweep
@pytest.mark.parametrize(("first", "changed"), [(Side.INTERNATIONAL, False), (Side.LOCAL, True)])
def test_a_bed_needs_both_sides_in_either_order_and_the_last_yes_sends_the_email(
    tour, first, changed, django_capture_on_commit_callbacks
):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    person = _accepted(tour)
    bed = _bed(person, nights=_keys(tour)[:2])
    last = Side.LOCAL if first == Side.INTERNATIONAL else Side.INTERNATIONAL
    by = UserFactory()

    assert not confirm(bed, side=first, by=by).final
    ledger = Ledger(tour)
    assert (to_confirm(ledger, first), to_confirm(ledger, last)) == (0, 1)
    if changed:  # other nights than the first side confirmed wait for it again
        assert not confirm(bed, side=last, by=by, nights=_keys(tour)[:1]).final
        ledger = Ledger(tour)
        assert (to_confirm(ledger, first), to_confirm(ledger, last)) == (1, 0)
        last = first
    assert not OutboundEmail.objects.exists()

    with django_capture_on_commit_callbacks(execute=True):
        assert confirm(bed, side=last, by=by).mails
    # A later change by the LOC waits for the international side and sends nothing yet.
    assert not confirm(bed, side=Side.LOCAL, by=by, nights=_keys(tour)[1:2]).final
    with pytest.raises(Refused, match="Only the LOC can change it now"):
        send_back(bed, side=Side.INTERNATIONAL, by=by, note="Other nights")

    bed.refresh_from_db()
    assert (bed.state, bed.change_nights) == (State.CONFIRMED, _keys(tour)[1:2])
    assert [(m.to, m.subject) for m in mail.outbox] == [
        ([person.user.email], f"Your bed is confirmed - {tour.name}")
    ]


@pytest.mark.sweep  # every line it runs is covered by the other accommodation tests
def test_the_locs_yes_is_final_with_one_side_or_for_a_role_the_loc_confirms_alone(tour, everyone):
    everyone.beds = 20
    everyone.save()
    blocks = {
        name: AccommodationBlock.objects.create(tournament=tour, name=name, beds=5)
        for name in ("LOC alone", "Both sides")
    }
    waiting = 0  # the international side's to-do count
    for mode, loc_only, final in (
        (ApprovalMode.INTERNATIONAL, True, True),
        (ApprovalMode.INTERNATIONAL, False, False),
        (ApprovalMode.REGULAR, False, True),  # one side only: the LOC's yes is the last
    ):
        tour.approval_mode = mode
        tour.save(update_fields=["approval_mode"])
        bed = _bed(_member(tour, RoleFactory(tournament=tour, beds_loc_only=loc_only)))

        assert confirm(bed, side=Side.LOCAL, by=UserFactory()).final is final, (mode, loc_only)
        waiting += not final
        expected = (
            waiting if mode == ApprovalMode.INTERNATIONAL else 0
        )  # one side: nothing to wait for
        assert to_confirm(Ledger(tour), Side.INTERNATIONAL) == expected, (mode, loc_only)
        shown = "beds_loc_only" in VolunteerRoleForm(tournament=tour).fields
        assert shown is (mode == ApprovalMode.INTERNATIONAL), "role form offers LOC alone"

    # The role of the picked block says whether the LOC confirms alone.
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    both = RoleFactory(tournament=tour, accommodation_block=blocks["Both sides"])
    loc_alone = RoleFactory(
        tournament=tour, accommodation_block=blocks["LOC alone"], beds_loc_only=True
    )
    for picked, final in (("LOC alone", True), ("Both sides", False)):
        person = _member(tour, both)
        give_role(person, loc_alone)
        set_block(person, blocks[picked].pk)
        assert confirm(_bed(person), side=Side.LOCAL, by=UserFactory()).final is final, picked


@pytest.mark.sweep
def test_the_approval_that_accepts_a_volunteer_picks_the_block_of_their_bed(tour, host_client):
    judges = AccommodationBlock.objects.create(tournament=tour, name="Judges", beds=2)
    for picked, block in ((ROLE_BLOCK, None), (str(judges.pk), "Judges")):
        person = make_applicant(tournament=tour, referee=False)

        host_client.post(
            _url(tour, "application_decide", pk=person.pk),
            decide_data(person, "approve", accommodation_block=picked),
        )

        person.refresh_from_db()
        assert person.status == Person.Status.APPROVED
        assert getattr(person.accommodation_block, "name", None) == block, picked


def _astray(tour):
    """Mia, accepted into the Soccer block by hand with the Soccer role, asks for a bed; then
    her role becomes Rescue."""
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=3)
    rescue = AccommodationBlock.objects.create(tournament=tour, name="Rescue", beds=3)
    referees = AccommodationBlock.objects.create(tournament=tour, name="Referees", parent=soccer)
    roles = {
        block.name: RoleFactory(tournament=tour, name=block.name, accommodation_block=block)
        for block in (soccer, rescue, referees)
    }
    person = _member(tour, roles["Soccer"])
    person.first_name = "Mia"
    person.save(update_fields=["first_name"])
    set_block(person, soccer.pk)
    bed = _bed(person)
    take_role(person, roles["Soccer"])
    give_role(person, roles["Rescue"])
    return person, bed, roles


def _block_items(tour, user):
    staff = staff_snapshot(user, tour)
    return {
        item.key: item
        for items in tournament_todo(TodoContext.load(tour, staff=staff, user=user)).values()
        for item in items
        if item.key.startswith("volunteers:blocks:")
    }


@pytest.mark.sweep
def test_a_role_change_that_leaves_a_picked_block_astray_is_a_to_do_for_the_loc_alone(
    tour, host, host_client
):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    person, bed, roles = _astray(tour)
    key = f"volunteers:blocks:{person.pk}"

    [item] = _block_items(tour, host).values()
    assert item.key == key and "Soccer" in item.hint and "Rescue" in item.hint
    assert _block_items(tour, _in_group(tour, Side.INTERNATIONAL)) == {}
    page = host_client.get(_url(tour, "accommodation_confirm", pk=person.pk))
    assert "now name Rescue" in page.content.decode()

    # A role inside the picked block matches it; so does one around it.
    give_role(person, roles["Referees"])
    assert _block_items(tour, host) == {}
    take_role(person, roles["Referees"])
    assert key in _block_items(tour, host)

    # The LOC's yes keeps the block: nothing is left to check.
    confirm(bed, side=Side.LOCAL, by=host)
    assert _block_items(tour, host) == {}


def test_a_role_change_warns_that_the_picked_block_is_astray(tour, host_client):
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=3)
    role = RoleFactory(tournament=tour, name="Soccer", accommodation_block=soccer)
    said = []
    for page in ("people list", "person page"):
        person = _member(tour, role)
        set_block(person, soccer.pk)
        _bed(person)
        if page == "people list":
            response = host_client.post(
                _url(tour, "people_inline_assign"),
                {"row": [person.pk], f"row_type_{person.pk}": person.league_type},
                headers={"X-Requested-With": "fetch"},
            )
            said = [response.json()["message"]]
        else:
            response = post_person_page(host_client, tour, person, assigned_roles=[])
            said = [str(message) for message in get_messages(response.wsgi_request)]

        assert any(
            "a block picked by hand, but their roles now name Everyone else" in s for s in said
        ), page


def test_the_loc_is_asked_before_going_over_the_beds_and_an_unconfirmed_post_saves_nothing(
    tour, host_client, everyone
):
    confirm(_bed(_accepted(tour)), side=Side.LOCAL, by=UserFactory())  # the one bed
    bed = _bed(_accepted(tour))
    url = _url(tour, "accommodation_confirm", pk=bed.person.pk)
    post = {"decision": "approve", "block": str(everyone.pk), "nights": bed.nights}

    for override in ("", "Everyone else, an older question"):
        response = host_client.post(url, post | {"override": override})

        bed.refresh_from_db()
        assert (response.status_code, bed.state) == (200, State.ASKED)
        assert OutboundEmail.objects.count() == 1  # the first bed's
        assert len(response.context["ask"]) == 2  # the default block and the total

    host_client.post(url, post | {"override": response.context["form"]["override"].value()})

    bed.refresh_from_db()
    assert (bed.state, OutboundEmail.objects.count()) == (State.CONFIRMED, 2)


def test_the_travel_times_name_the_tournament_s_zone(tour, host_client):
    tour.timezone = "Europe/Berlin"
    tour.save(update_fields=["timezone"])
    person = _accepted(tour)
    arrival = datetime.datetime(2027, 4, 8, 14, 0, tzinfo=zoneinfo.ZoneInfo(tour.timezone))
    bed = _bed(person, arrival_at=arrival)

    confirm_page = host_client.get(_url(tour, "accommodation_confirm", pk=bed.person.pk))
    overview = host_client.get(_url(tour, "accommodation"))
    own_page = signed_in(person.user).get(_url(tour, "volunteer_accommodation"))

    assert "Arrives Thu 8 Apr, 14:00 CEST." in confirm_page.content.decode()
    assert "arrives Thu 8 Apr, 14:00 CEST" in overview.content.decode()
    assert own_page.content.decode().count("Time zone: Europe/Berlin.") == 2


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


@pytest.mark.sweep
def test_the_nights_run_from_the_first_day_volunteers_help_to_the_last_and_start_ticked(tour):
    for before, after, first, last in ((0, 0, 0, 2), (2, 1, -2, 3)):
        tour.availability_days_before, tour.availability_days_after = before, after
        tour.save(update_fields=["availability_days_before", "availability_days_after"])
        assert _keys(tour) == _keys_at(tour, *range(first, last + 1))

    # The nights start ticked from the days the volunteer can help.
    tour.availability_days_before = tour.availability_days_after = 1
    tour.save(update_fields=["availability_days_before", "availability_days_after"])
    tz = zoneinfo.ZoneInfo(tour.timezone)
    for days in ((0, 1, 2), (-1, 0, 2, 3)):  # the night of each day; two runs of days
        person = _accepted(tour)
        for offset in days:
            day = _day(tour, offset)
            PersonAvailability.objects.create(
                person=person,
                starts_at=datetime.datetime.combine(day, datetime.time(9), tz),
                ends_at=datetime.datetime.combine(day, datetime.time(12), tz),
            )
        assert prefilled_nights(person) == _keys_at(tour, *days)

    # The organizer adds the days before the tournament volunteers can help on.
    day = _day(tour, -1)
    window = (
        datetime.datetime.combine(day, datetime.time(9), tz),
        datetime.datetime.combine(day, datetime.time(12), tz),
    )
    check_window_in_tournament(tour, *window)
    tour.availability_days_before = 0
    tour.save(update_fields=["availability_days_before"])
    with pytest.raises(ValidationError):
        check_window_in_tournament(tour, *window)


def _decided(person, state):
    bed = _bed(person, note="Late train")
    bed.state, bed.decided_by, bed.decision_note = state, UserFactory(), "Noted"
    bed.save()
    return Person.objects.get(pk=person.pk)


@pytest.mark.sweep  # every line it runs is covered by the other accommodation tests
def test_a_decided_request_is_asked_again_when_its_nights_or_times_change(tour):
    for state, change, reopened in (
        (State.CONFIRMED, {"nights": "all"}, True),
        (State.CONFIRMED, {"arrival_at": "set"}, True),
        (State.CONFIRMED, {"note": "Vegan breakfast"}, False),
        (State.CONFIRMED, {"proof_link": "https://example.test/ticket"}, False),
        (State.DECLINED, {"nights": "all"}, True),
        (State.REWORK, {"note": "Changed"}, True),
        (State.ASKED, {"nights": "all"}, False),
    ):
        person = _decided(_accepted(tour), state)
        values = {"note": "Late train"} | change
        if values.get("nights") == "all":
            values["nights"] = _keys(tour)
        if values.get("arrival_at") == "set":
            values["arrival_at"] = timezone.now()

        bed, said = _ask(person, **values)

        bed.refresh_from_db()
        assert said is reopened, (state, change)
        expected = (State.ASKED, "") if reopened else (state, "Noted")
        assert (bed.state, bed.decision_note) == expected, (state, change)


def _form(tour, files, stored=None, remove=()):
    data = {"need_bed": "on", "nights": _keys(tour)[:1], "remove": [str(pk) for pk in remove]}
    return VolunteerAccommodationForm(
        data, MultiValueDict({"files": files}), tournament=tour, request=stored
    )


@pytest.mark.usefixtures("media")
def test_a_request_holds_at_most_ten_files_and_one_removal_frees_one_slot(tour, monkeypatch):
    for stored, removed, uploads, valid in (
        (0, 0, MAX_FILES, True),
        (0, 0, MAX_FILES + 1, False),
        (MAX_FILES, 1, 1, True),
    ):
        bed = None
        if stored:
            bed = _bed(_accepted(tour), uploads=[_upload(f"{n}.pdf") for n in range(stored)])
        remove = list(bed.files.values_list("pk", flat=True)[:removed]) if bed else []

        form = _form(tour, [_upload(f"new{n}.pdf") for n in range(uploads)], bed, remove)

        assert form.is_valid() is valid, (stored, removed, uploads)

    # Repeating one removal does not make room for two uploads.
    person = _accepted(tour)
    bed = _bed(person, uploads=[_upload(f"{n}.pdf") for n in range(10)])
    original = set(bed.files.values_list("pk", flat=True))
    remove = min(original)
    response = signed_in(person.user).post(
        _url(tour, "volunteer_accommodation"),
        {
            "need_bed": "on",
            "nights": bed.nights,
            "remove": [remove, remove],
            "files": [_upload("train.pdf"), _upload("flight.pdf")],
        },
    )
    assert set(bed.files.values_list("pk", flat=True)) == original
    assert "files" in response.context["form"].errors

    # A file over the size limit is refused.
    monkeypatch.setattr("core.forms.accommodation.MAX_FILE_BYTES", 4)
    form = _form(tour, [_upload(content=b"12345")])
    assert not form.is_valid()
    assert form.errors["files"] == ["ticket.pdf: File is too large (max 50 MB)."]


@pytest.mark.sweep  # every line it runs is covered by the other accommodation tests
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("media")
def test_two_uploads_cannot_both_take_the_last_slot(tour):
    """Two database connections need real commits and a database flush after the race."""
    person = _accepted(tour)
    bed = _bed(person, uploads=[_upload(f"{n}.pdf") for n in range(9)])
    first, second = signed_in(person.user), signed_in(person.user)
    url = _url(tour, "volunteer_accommodation")
    data = {"need_bed": "on", "nights": bed.nights}

    response = race_writes(
        lambda: first.post(url, data | {"files": [_upload("train.pdf")]}),
        lambda: second.post(url, data | {"files": [_upload("flight.pdf")]}),
    )

    assert "files" in response.context["form"].errors
    assert set(bed.files.values_list("original_name", flat=True)) == {
        *(f"{n}.pdf" for n in range(9)),
        "train.pdf",
    }


@pytest.mark.usefixtures("media")
def test_proof_files_are_served_to_their_readers_and_go_with_the_request(
    tour, host, django_capture_on_commit_callbacks
):
    # A stale removal explains the failed save even when no files remain.
    person = _accepted(tour)
    bed = _bed(person, uploads=[_upload()])
    client = signed_in(person.user)
    url = _url(tour, "volunteer_accommodation")
    data = {"need_bed": "on", "nights": bed.nights, "remove": [bed.files.get().pk]}
    client.post(url, data)
    response = client.post(url, data | {"files": [_upload("train.pdf")]})
    assert not bed.files.exists()
    error = response.context["form"].errors["remove"][0]
    assert error in response.content.decode()

    # A proof file is served to its volunteer and the confirmers only.
    owner = _accepted(tour)
    bed = _bed(owner, uploads=[_upload()])
    readers = {"owner": owner.user, "loc": host, "other": _accepted(tour).user}
    for reader, status in (("owner", 200), ("loc", 200), ("other", 404)):
        response = signed_in(readers[reader]).get(
            _url(tour, "accommodation_file", file_pk=bed.files.get().pk)
        )
        assert response.status_code == status, reader
        if status == 200:
            assert b"".join(response.streaming_content) == b"%PDF-1.4 ticket"

    # A volunteer who needs no bed loses the request and its files.
    client = signed_in(owner.user)
    stored = Path(ProofFile.objects.get(request=bed).file.path)
    assert stored.exists()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, {"nights": _keys(tour)[:1]})
    assert not AccommodationRequest.objects.filter(person=owner).exists()
    assert not stored.exists()


def test_a_request_saved_or_decided_since_the_page_was_opened_is_not_overwritten(tour, host):
    person = _accepted(tour)
    client, url = signed_in(person.user), _url(tour, "volunteer_accommodation")

    def opened():
        return client.get(url).context["form"]["token"].value()

    data = {"need_bed": "on", "nights": _keys(tour)[:1]}
    first = opened()
    assert client.post(url, data | {"token": first, "note": "Late train"}).status_code == 302
    later = opened()
    bed = AccommodationRequest.objects.get(person=person)
    confirm(bed, side=Side.LOCAL, by=host)

    for token in (first, later):  # before the first save, and before the decision
        for change in ({"note": "Typed here"}, {"need_bed": ""}):
            response = client.post(url, data | {"token": token, "note": "Typed here"} | change)
            assert response.status_code == 409
            assert response.context["form"]["note"].value() == "Typed here"
            assert response.context["form"]["token"].value() == token
    bed.refresh_from_db()
    assert (bed.state, bed.note) == (State.CONFIRMED, "Late train")

    # A request withdrawn meanwhile is not asked again by an older tab.
    kept = opened()
    client.post(url, {"token": kept})
    assert client.post(url, data | {"token": kept}).status_code == 409
    assert not AccommodationRequest.objects.filter(person=person).exists()


@pytest.mark.sweep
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


def test_the_checklist_step_follows_the_request(tour):
    for status, setup, expected in (
        (Person.Status.APPLIED, None, "waiting"),
        (Person.Status.APPROVED, None, "todo"),
        (Person.Status.APPROVED, {}, "todo"),  # asked, no proof yet
        (Person.Status.APPROVED, {"proof_link": "https://example.test/t"}, "waiting"),
        (Person.Status.APPROVED, State.CONFIRMED, "done"),
        (Person.Status.APPROVED, State.REWORK, "todo"),
        (Person.Status.APPROVED, State.DECLINED, "closed"),
    ):
        person = PersonFactory(tournament=tour, status=status, user=UserFactory())
        if isinstance(setup, dict):
            _bed(person, **setup)
        elif setup is not None:
            person = _decided(person, setup)

        steps = {row["step"].key: row["state"] for row in checklist(tour, person.user)}

        assert steps["accommodation"] == expected, (status, setup)

    tour.accommodation_enabled = False
    tour.save(update_fields=["accommodation_enabled"])
    assert "accommodation" not in {row["step"].key for row in checklist(tour, person.user)}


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


def test_the_blocks_are_refused_unless_they_make_one_tree_with_one_default(
    tour, host_client, everyone
):
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=4)
    field = AccommodationBlock.objects.create(tournament=tour, name="Field", beds=2, parent=soccer)
    role = RoleFactory(tournament=tour)
    base = {"everyone": _row(everyone), "soccer": _row(soccer), "field": _row(field)}
    cases = {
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
    }
    before = _setup(tour)
    for case, change in cases.items():
        rows = base | change

        response = host_client.post(_url(tour, "accommodation_blocks"), _blocks_post(rows.values()))

        assert response.status_code == 200, case  # the form again, with the error
        assert _setup(tour) == before, case


def test_a_single_block_is_the_default_and_a_new_block_can_start_inside_another(
    public_tournament, host_client
):
    url = _url(public_tournament, "accommodation_blocks")

    host_client.post(url, _blocks_post([{"name": "Everyone", "beds": "4"}]))

    block = AccommodationBlock.objects.get()
    assert block.is_default
    form = host_client.get(f"{url}?inside={block.pk}").context["formset"].forms[-1]
    assert str(form["parent"].value()) == str(block.pk)


def test_saving_the_blocks_points_the_roles_and_a_deleted_block_hands_on_its_beds_and_people(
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
    picked, unpicked = _accepted(tour), _accepted(tour)
    set_block(picked, referees.pk)
    set_block(unpicked, judges.pk)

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
    picked.refresh_from_db()
    unpicked.refresh_from_db()
    assert (picked.accommodation_block, unpicked.accommodation_block) == (soccer, None)
    referee.refresh_from_db()
    assert referee.accommodation_block is None


def test_the_copied_setup_has_the_blocks_and_their_roles_but_no_request(tour):
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=6)
    block = AccommodationBlock.objects.create(tournament=tour, name="Referees", parent=soccer)
    role = RoleFactory(
        tournament=tour, name="Referee", accommodation_block=block, beds_loc_only=True
    )
    _bed(_member(tour, role))
    for builtin in (referee_role(tour), permission_role(tour, "soccer.inspector")):
        builtin.beds_loc_only = True
        builtin.save(update_fields=["beds_loc_only"])
    target = TournamentFactory(slug="next")
    builtins = referee_role(target), permission_role(target, "soccer.inspector")

    copy_setup(tour, target)

    copied = AccommodationBlock.objects.filter(tournament=target)
    assert _setup(target) == _setup(tour)
    referee = target.roles.get(name="Referee")
    assert referee.accommodation_block == copied.get(name="Referees")
    assert referee.beds_loc_only
    assert not AccommodationRequest.objects.filter(person__tournament=target).exists()
    target.refresh_from_db()
    assert not target.accommodation_enabled
    for builtin in builtins:  # a copied builtin role keeps who confirms its beds
        builtin.refresh_from_db()
        assert builtin.beds_loc_only, builtin


@pytest.mark.sweep  # every line it runs is covered by the other accommodation tests
def test_the_previous_release_still_adds_rows_without_the_columns_0013_adds(tour):
    """The previous release doesn't know the columns ``0013_accommodation`` adds and leaves them
    out of its INSERT: the database fills them, the ones that can't be empty with their default
    (docs/deploy.md)."""
    for model in (Tournament, Role):
        added = [
            model._meta.get_field(op.name)
            for op in import_module("core.migrations.0013_accommodation").Migration.operations
            if isinstance(op, AddField) and op.model_name == model._meta.model_name
        ]
        assert added
        original = tour if model is Tournament else RoleFactory(tournament=tour, beds_loc_only=True)
        columns = [
            f.column for f in model._meta.concrete_fields if not f.primary_key and f not in added
        ]
        q = connection.ops.quote_name
        unique = {"slug": "slug || '-old'", "name": "name || ' (old)'"}
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {q(model._meta.db_table)} ({', '.join(q(c) for c in columns)}) "
                f"SELECT {', '.join(unique.get(c, q(c)) for c in columns)} "
                f"FROM {q(model._meta.db_table)} WHERE id = %s RETURNING id",
                [original.pk],
            )
            (pk,) = cursor.fetchone()

        copy = model.objects.get(pk=pk)
        assert {f.attname: getattr(copy, f.attname) for f in added} == {
            f.attname: None if f.null else f.get_default() for f in added
        }
