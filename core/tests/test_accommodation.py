"""Accommodation (Shape 4, ``core.people.accommodation``): who confirms for which side, the beds
the blocks (nested, one the default) and the total allow and the LOC's yes to more, the two
confirmations in either order and the e-mail, the block picked on acceptance (and the LOC's
to-do when a role change leaves it matching no role), the nights offered
and first ticked, the confirmed nights, when a decided request is asked again, the proof of
travel (its limits, who reads it, when it is deleted), the checklist step, the Blocks tab and
the copied setup."""

import datetime
import zoneinfo
from pathlib import Path

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils.datastructures import MultiValueDict

from core.forms.accommodation import VolunteerAccommodationForm
from core.people.accommodation import (
    MAX_FILES,
    Ledger,
    confirm,
    decline,
    offered_nights,
    save_request,
    send_back,
    set_block,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalMode, Side
from core.people.checklist import checklist
from core.people.models import Person
from core.people.service import give_role, permission_role, referee_role
from core.setup.copy_tournament import copy_setup
from core.tests.factories import (
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.person_page_helpers import post_person_page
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
        "proof_link": "",
        "proof_note": "",
        "uploads": [],
        "remove": [],
    }
    return save_request(person, **(values | fields))


def _bed(person, **fields) -> AccommodationRequest:
    return _ask(person, **fields)[0]


def _upload(name="ticket.pdf", content=b"%PDF-1.4 ticket"):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


def _url(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _member(tour, role):
    person = _accepted(tour)
    give_role(person, role)
    return person


# --- who confirms -----------------------------------------------------------------------------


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

        assert (ledger.taken[everyone.pk, night], ledger.total[night]) == (held, held), mode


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
        assert (response.status_code, bed.state, len(mail.outbox)) == (200, State.ASKED, 1)
        assert len(response.context["ask"]) == 2  # the default block and the total

    host_client.post(url, post | {"override": response.context["form"]["override"].value()})

    bed.refresh_from_db()
    assert (bed.state, len(mail.outbox)) == (State.CONFIRMED, 2)


def test_the_travel_times_name_the_tournament_s_zone(tour, host_client):
    tour.timezone = "Europe/Berlin"
    tour.save(update_fields=["timezone"])
    arrival = datetime.datetime(2027, 4, 8, 14, 0, tzinfo=zoneinfo.ZoneInfo(tour.timezone))
    person = _accepted(tour, arrival_at=arrival, departure_unknown=True)
    bed = _bed(person)

    confirm_page = host_client.get(_url(tour, "accommodation_confirm", pk=bed.person.pk))
    overview = host_client.get(_url(tour, "accommodation"))
    own_page = signed_in(person.user).get(_url(tour, "volunteer_form"))

    assert "Arrives Thu 8 Apr, 14:00 CEST." in confirm_page.content.decode()
    assert "Arrives Thu 8 Apr, 14:00 CEST. Departure not known yet." in overview.content.decode()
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


def _decided(person, state):
    bed = _bed(person, note="Late train")
    bed.state, bed.decided_by, bed.decision_note = state, UserFactory(), "Noted"
    bed.save()
    return Person.objects.get(pk=person.pk)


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
    assert "files" in response.context["bed_section"]["form"].errors

    # A file over the size limit is refused.
    monkeypatch.setattr("core.forms.accommodation.MAX_FILE_BYTES", 4)
    form = _form(tour, [_upload(content=b"12345")])
    assert not form.is_valid()
    assert form.errors["files"] == ["ticket.pdf: File is too large (max 50 MB)."]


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
    error = response.context["bed_section"]["form"].errors["remove"][0]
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
