"""Accommodation (``core.people.accommodation``): the form an organizer opens for accepted
volunteers, what it asks, who confirms the bed and when, the limits of the blocks, and the Blocks
tab."""

import datetime

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import address
from core.models import RegistrationCase
from core.people.accommodation import (
    MAX_FILES,
    Ledger,
    NeedsConfirm,
    Refused,
    confirm,
    night_words,
    offered_days,
    open_forms,
    remind_due,
    set_block,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.approval_models import ApprovalMode
from core.people.bed_decisions import confirm_many, give_none, reopen, send_back
from core.people.service import give_role
from core.setup.copy_tournament import copy_setup
from core.tests.factories import (
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    loc_member,
)

pytestmark = pytest.mark.django_db
State = AccommodationRequest.State
Purpose = MailTemplate.Purpose


@pytest.fixture
def tour(public_tournament):
    """Accommodation offered, one default block of one bed per night."""
    public_tournament.accommodation_enabled = True
    public_tournament.save(update_fields=["accommodation_enabled"])
    AccommodationBlock.objects.create(
        tournament=public_tournament, name="Everyone else", beds=1, is_default=True
    )
    return public_tournament


@pytest.fixture
def everyone(tour):
    return AccommodationBlock.objects.get(tournament=tour, is_default=True)


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def url(tour, name, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def accepted(tour, **fields):
    fields = {"accommodation_support": True, "user": UserFactory(), **fields}
    return PersonFactory(tournament=tour, status="approved", **fields)


def member(tour, role):
    person = accepted(tour)
    give_role(person, role)
    return person


def due():
    return timezone.localdate() + datetime.timedelta(days=5)


def opened(person):
    open_forms([person], due_on=due(), by=UserFactory())
    return AccommodationRequest.objects.get(person=person)


def answers(tour, **changes):
    first, last = offered_days(tour)
    return {
        "answer": "needed",
        "travel_mode": "car",
        "proof_note": "Leaving Graz at 8:00, there by 16:00",
        "arrives_on": first.isoformat(),
        "leaves_on": last.isoformat(),
        "room": "any",
        "consent": "on",
        **changes,
    }


def answer(client, tour, person, **changes):
    """``person`` sends the form as their page shows it, with ``changes``."""
    client.force_login(person.user)
    page = client.get(url(tour, "volunteer_accommodation"))
    form = page.context.get("form") if page.context else None
    token = {field.html_name: field.value() for field in form.hidden_fields()} if form else {}
    token |= {name: value for name, value in _hidden(page).items() if name not in token}
    response = client.post(
        url(tour, "volunteer_accommodation"), {**token, **answers(tour, **changes)}
    )
    return response, AccommodationRequest.objects.filter(person=person).first()


def _hidden(page) -> dict:
    import re

    pairs = re.findall(
        r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"', page.content.decode()
    )
    return {name: value for name, value in pairs if name != "csrfmiddlewaretoken"}


def answered(person):
    """A form answered for every offered night."""
    opened(person)
    return answer(Client(), person.tournament, person)[1]


def mailed(person, purpose):
    rows = OutboundEmail.objects.filter(to_email=address(person))
    return sum(purpose.value in row.types for row in rows)


# --- the form ---------------------------------------------------------------------------------


def test_an_organizer_opens_the_form_for_several_with_a_deadline(tour, host_client):
    one, other = accepted(tour), accepted(tour)
    host_client.post(
        url(tour, "accommodation"),
        {"action": "open", "people": [one.pk, other.pk], "due_on": due().isoformat()},
    )
    for person in (one, other):
        request = AccommodationRequest.objects.get(person=person)
        assert (request.state, request.due_on) == (State.FORM, due())
        assert mailed(person, Purpose.ACCOMMODATION_FORM) == 1


def test_the_deadline_moves_for_one_form_or_for_all_without_an_answer(tour, host_client):
    one, other, done = (opened(accepted(tour)) for _ in range(3))
    done.state = State.ASKED
    done.save()
    kept = done.due_on
    page = url(tour, "accommodation")
    later = due() + datetime.timedelta(days=3)

    def tokens():
        rows = host_client.get(page).context["unanswered"]
        return {f"token_{row['request'].pk}": row["token"] for row in rows}

    old = tokens()
    data = {"action": "move_deadline", "request": one.pk, "token": old[f"token_{one.pk}"]}
    host_client.post(page, {**data, "due_on": "2001-01-01"})  # a day that is over
    host_client.post(page, {**data, "due_on": later.isoformat()})
    everyone = {"action": "move_deadlines", "due_on": (later + datetime.timedelta(days=1))}
    assert host_client.post(page, {**everyone, **old}).status_code == 409  # one changed since
    for request in (one, other, done):
        request.refresh_from_db()
    assert [one.due_on, other.due_on] == [later, kept]
    host_client.post(page, {**everyone, **tokens()})
    for request in (one, other, done):
        request.refresh_from_db()
    assert [one.due_on, other.due_on, done.due_on] == [everyone["due_on"]] * 2 + [kept]


def test_the_day_to_answer_by_goes_once_they_answered(tour, client):
    person = accepted(tour)
    opened(person)
    client.force_login(person.user)
    pages = [url(tour, name) for name in ("volunteer_form", "volunteer_accommodation")]
    assert all("Please answer by" in client.get(page).content.decode() for page in pages)
    answer(client, tour, person)
    assert not any("Please answer by" in client.get(page).content.decode() for page in pages)


def test_nobody_answers_a_form_that_was_not_opened(tour, client):
    response, request = answer(client, tour, accepted(tour))
    assert request is None
    assert response.status_code == 302


def test_an_answer_waits_for_the_organizers(tour, client):
    person = accepted(tour)
    opened(person)
    _response, request = answer(client, tour, person, room="female", note="Near the lift")
    assert (request.state, request.room, request.note) == (State.ASKED, "female", "Near the lift")
    assert len(request.nights) == (request.leaves_on - request.arrives_on).days


@pytest.mark.parametrize(
    "changes",
    [
        {"travel_mode": ""},
        {"room": ""},
        {"consent": ""},
        {"answer": ""},
        {"travel_mode": "flight"},  # a flight or a train needs proof
        {"travel_mode": "train"},
        {"proof_note": ""},  # a car needs the travel plans in words
        {"arrives_on": "2001-01-01"},
    ],
)
def test_the_form_is_refused_while_something_is_missing(tour, client, changes):
    person = accepted(tour)
    opened(person)
    response, request = answer(client, tour, person, **changes)
    assert response.context["form"].errors
    assert request.state == State.FORM


@pytest.mark.parametrize("proof", ["file", "link"])
def test_a_ticket_or_a_link_proves_a_flight(tour, client, proof):
    person = accepted(tour)
    opened(person)
    ticket = SimpleUploadedFile("t.pdf", b"%PDF-1.4 ticket", content_type="application/pdf")
    given = {"files": [ticket]} if proof == "file" else {"proof_link": "https://example.com/t"}
    _response, request = answer(client, tour, person, travel_mode="flight", **given)
    assert request.state == State.ASKED


def test_a_form_takes_ten_files_none_of_them_too_large(tour, client, monkeypatch):
    person = accepted(tour)
    opened(person)

    def tickets(count):
        pdf = {"content": b"%PDF-1.4 ticket", "content_type": "application/pdf"}
        return [SimpleUploadedFile(f"{n}.pdf", **pdf) for n in range(count)]

    _response, request = answer(
        client, tour, person, travel_mode="flight", files=tickets(MAX_FILES + 1)
    )
    assert (request.state, request.files.count()) == (State.FORM, 0)
    _response, request = answer(
        client, tour, person, travel_mode="flight", files=tickets(MAX_FILES)
    )
    assert (request.state, request.files.count()) == (State.ASKED, MAX_FILES)
    # One deleted frees one place.
    gone = request.files.first().pk
    answer(client, tour, person, travel_mode="flight", files=tickets(1), remove=[gone])
    assert (request.files.count(), request.files.filter(pk=gone).exists()) == (MAX_FILES, False)
    # Without a need for a bed they all go.
    answer(client, tour, person, answer="not_needed")
    assert not request.files.exists()

    monkeypatch.setattr("core.forms.accommodation.MAX_FILE_BYTES", 4)
    other = accepted(tour)
    opened(other)
    response, request = answer(client, tour, other, travel_mode="flight", files=tickets(1))
    assert "too large" in str(response.context["form"].errors["files"])
    assert request.state == State.FORM


@pytest.mark.parametrize(
    ("said", "status", "state"),
    [("not_needed", "approved", State.NOT_NEEDED), ("not_coming", "withdrawn", None)],
)
def test_someone_without_a_bed_skips_the_rest_and_who_cannot_come_withdraws(
    tour, client, said, status, state
):
    person = accepted(tour)
    opened(person)
    _response, request = answer(
        client, tour, person, answer=said, travel_mode="", room="", consent=""
    )
    person.refresh_from_db()
    assert (person.status, request and request.state) == (status, state)


@pytest.mark.parametrize("mode", ["bus", "flight"])
def test_only_what_belongs_to_the_way_of_travelling_is_kept(tour, client, mode):
    person = accepted(tour)
    opened(person)
    link = "https://example.com/t"
    _response, request = answer(client, tour, person, travel_mode=mode, proof_link=link)
    # The travel times are a driver's, the proof is a passenger's.
    assert (request.proof_note, request.proof_link) == ("", link if mode == "flight" else "")


# --- the decision -----------------------------------------------------------------------------


def test_only_the_registered_get_a_bed_at_an_international_event(tour):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save()
    request = answered(accepted(tour))
    form = OutboundEmail.objects.get(types__has_tag=Purpose.ACCOMMODATION_FORM)
    assert (
        "registration in Cvent, RoboCup&#x27;s registration system, must be complete"
        in form.html_body
    )
    with pytest.raises(Refused):
        confirm(request, by=UserFactory())
    RegistrationCase.objects.create(person=request.person, state="registered")
    request = AccommodationRequest.objects.get(pk=request.pk)
    confirm(request, by=UserFactory())
    assert request.state == State.CONFIRMED
    assert mailed(request.person, Purpose.ACCOMMODATION_CONFIRMED) == 1


def test_the_loc_reads_the_proof_and_confirms_the_bed(tour, client):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save()
    person = accepted(tour, travelling_with_team=True)  # needs no registration of their own
    opened(person)
    ticket = SimpleUploadedFile("t.pdf", b"%PDF-1.4 ticket", content_type="application/pdf")
    _response, request = answer(client, tour, person, travel_mode="train", files=[ticket])
    proof = url(tour, "accommodation_file", file_pk=request.files.get().pk)
    client.force_login(accepted(tour).user)
    assert client.get(proof).status_code == 404
    client.force_login(loc_member(tour))
    assert b"".join(client.get(proof).streaming_content) == b"%PDF-1.4 ticket"
    page = url(tour, "accommodation_confirm", pk=person.pk)
    client.post(page, {"decision": "approve", "token": client.get(page).context["token"]})
    request.refresh_from_db()
    assert request.state == State.CONFIRMED


def test_several_beds_are_confirmed_at_once_and_the_rest_is_named(tour):
    first, second, no_ticket, older = (
        answered(accepted(tour, last_name=name)) for name in ("First", "Second", "Third", "Zuse")
    )
    # Someone who asked before the form had the question has not said how they travel.
    for request, mode in ((no_ticket, "flight"), (older, "")):
        request.travel_mode = mode
        request.save()
    ledger = Ledger(tour)
    done, left = confirm_many(ledger.requests, by=UserFactory(), ledger=ledger)
    # One bed per night: the second goes over the beds, which needs a yes of its own.
    assert done == [first.person.full_name]
    assert [
        request.person.full_name in line
        for request, line in zip((second, no_ticket, older), left, strict=True)
    ] == [True] * 3
    assert mailed(first.person, Purpose.ACCOMMODATION_CONFIRMED) == 1


def test_a_request_that_changed_refuses_all_the_selected(tour, host_client):
    one, other = answered(accepted(tour)), answered(accepted(tour))
    rows = host_client.get(url(tour, "accommodation")).context["rows"]
    tokens = {f"token_{row['request'].pk}": row["token"] for row in rows}
    send_back(other, by=UserFactory(), note="The ticket is cut off.")
    data = {"action": "confirm_many", "bed": [one.pk, other.pk], **tokens}
    assert host_client.post(url(tour, "accommodation"), data).status_code == 409
    one.refresh_from_db()
    assert one.state == State.ASKED


def test_the_requests_are_filtered_by_state_night_and_registration(tour, host_client):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save()
    asked, form = answered(accepted(tour, travelling_with_team=True)), opened(accepted(tour))
    for query, found in (
        ({"state": "asked"}, [asked]),
        ({"night": asked.nights[0]}, [asked]),
        ({"registration": "open"}, [form]),
        ({"registration": "team"}, [asked]),  # as they said: nobody registered them here
        ({"registration": "done"}, []),
        ({"registration": "open", "state": "asked"}, []),
    ):
        rows = host_client.get(url(tour, "accommodation"), query).context["rows"]
        assert [row["request"] for row in rows] == found, query


def test_more_beds_than_there_are_need_a_second_yes(tour):
    first, second = answered(accepted(tour)), answered(accepted(tour))
    confirm(first, by=UserFactory())
    with pytest.raises(NeedsConfirm):
        confirm(second, by=UserFactory(), ledger=Ledger(tour))


def test_a_confirmed_form_is_read_only_until_it_is_reopened(tour, client):
    request = answered(accepted(tour))
    confirm(request, by=UserFactory())
    answer(client, tour, request.person, room="male")
    request.refresh_from_db()
    assert (request.state, request.room) == (State.CONFIRMED, "any")
    reopen(request, by=UserFactory())
    _response, request = answer(client, tour, request.person, room="male")
    assert (request.state, request.room) == (State.ASKED, "male")


def test_a_stay_can_be_read_but_not_changed_after_the_archive(tour, client):
    request = answered(accepted(tour))
    confirm(request, by=UserFactory())
    tour.is_archived = True
    tour.save()
    client.force_login(request.person.user)
    form = url(tour, "volunteer_accommodation")
    for page in (form, url(tour, "volunteer_form")):
        shown = client.get(page)
        assert shown.status_code == 200
        assert night_words(request.confirmed_nights, long=True) in shown.content.decode()
        assert 'name="room"' not in shown.content.decode()
    assert client.post(form, answers(tour)).status_code == 423


def test_an_answer_from_a_page_opened_before_a_decision_is_refused(tour, client):
    request = answered(accepted(tour))
    client.force_login(request.person.user)
    page = client.get(url(tour, "volunteer_accommodation"))
    token = {field.html_name: field.value() for field in page.context["form"].hidden_fields()}
    send_back(request, by=UserFactory(), note="The ticket is cut off.")
    late = client.post(
        url(tour, "volunteer_accommodation"),
        {**answers(tour, room="male"), **_hidden(page), **token},
    )
    assert late.status_code == 409
    request.refresh_from_db()
    assert (request.state, request.room) == (State.REWORK, "any")


def test_a_decision_on_a_changed_form_is_refused_and_keeps_the_note(tour, host_client):
    request = answered(accepted(tour))
    page = url(tour, "accommodation_confirm", pk=request.person_id)
    token = host_client.get(page).context["token"]
    send_back(request, by=UserFactory(), note="The ticket is cut off.")
    decision = {"decision": "approve", "note": "See you there.", "token": token}
    refused = host_client.post(page, decision)
    assert refused.status_code == 409
    assert "See you there." in refused.content.decode()
    # Sent again as the refused page shows it, it is still the older one.
    assert (
        host_client.post(page, {**decision, "token": refused.context["token"]}).status_code == 409
    )
    request.refresh_from_db()
    assert request.state == State.REWORK


def test_a_form_sent_back_is_answered_again(tour, client):
    request = answered(accepted(tour))
    send_back(request, by=UserFactory(), note="The ticket is cut off.")
    request.refresh_from_db()
    assert request.state == State.REWORK
    _response, request = answer(client, tour, request.person)
    assert request.state == State.ASKED


@pytest.mark.parametrize("decision", ["rework", "reopen"])
def test_asking_again_after_the_deadline_needs_a_new_day(tour, host_client, decision):
    request = answered(accepted(tour))
    if decision == "reopen":
        confirm(request, by=UserFactory())
    over = timezone.localdate() - datetime.timedelta(days=1)
    request.due_on = over
    request.save()
    name = "accommodation" if decision == "reopen" else "accommodation_confirm"
    page = url(tour, name, **({} if decision == "reopen" else {"pk": request.person_id}))
    post = {"action": "reopen", "request": request.pk, "decision": "rework", "note": "The ticket."}
    for day in ("", over.isoformat()):
        host_client.post(page, {**post, "due_on": day})
        request.refresh_from_db()
        assert request.state == (State.CONFIRMED if decision == "reopen" else State.ASKED)

    said = host_client.post(page, {**post, "due_on": due().isoformat()}, follow=True)
    request.refresh_from_db()
    assert (request.state in (State.FORM, State.REWORK), request.due_on) == (True, due())
    assert ("They got no email about this" in said.content.decode()) == (decision == "reopen")
    reminders = OutboundEmail.objects.filter(types__has_tag=Purpose.ACCOMMODATION_REMINDER)
    assert reminders.count() == (decision == "rework")


def test_the_email_about_no_bed_goes_out_as_edited_or_not_at_all(tour, host_client):
    request = answered(accepted(tour, first_name="Ada"))
    page = url(tour, "accommodation_no_bed", pk=request.person_id)
    shown = host_client.get(page, {"as": "waitlist"}).context
    assert "if one becomes free" in shown["body"]
    text = {"subject": "About your bed", "body": "<p>Dear ${first_name}, we are full.</p>"}
    post = {"as": "waitlist", "token": shown["token"], **text}
    assert host_client.post(page, {**post, "body": " "}).status_code == 200  # nothing to send
    host_client.post(page, {**post, "action": "send"})
    request.refresh_from_db()
    mail = OutboundEmail.objects.get(types__has_tag=Purpose.BED_WAITLISTED)
    assert request.state == State.WAITLISTED
    assert (mail.subject, "Dear Ada, we are full." in mail.html_body) == ("About your bed", True)

    stale = host_client.post(page, {**post, "as": "declined", "action": "silent"})
    assert (stale.status_code, stale.context["subject"]) == (409, "About your bed")
    shown = host_client.get(page, {"as": "declined"}).context
    assert "if one becomes free" not in shown["body"]  # only the waiting list promises that
    host_client.post(page, {"as": "declined", "token": shown["token"], "action": "silent"})
    request.refresh_from_db()
    assert request.state == State.DECLINED
    assert mailed(request.person, Purpose.BED_WAITLISTED) == 1


def test_the_longest_wait_for_a_bed_comes_first_and_a_new_answer_keeps_the_place(tour, host_client):
    newer, older = answered(accepted(tour)), answered(accepted(tour))
    for request in (older, newer):
        give_none(request, State.WAITLISTED, by=UserFactory())
    older.decided_at = newer.decided_at - datetime.timedelta(days=3)
    older.save()
    since = older.decided_at

    _response, older = answer(Client(), tour, older.person, room="male")

    assert (older.state, older.decided_at, older.room) == (State.WAITLISTED, since, "male")
    context = host_client.get(url(tour, "accommodation")).context
    assert [row["request"] for row in context["listed"]] == [older, newer]
    assert not sum(Ledger(tour).pending.values())  # who waits for a bed counts in no night


def test_a_reminder_goes_out_once_per_deadline_and_nothing_is_released(tour):
    tour.accommodation_reminder_days = 7
    tour.save()
    request = opened(accepted(tour))
    remind_due(tour, timezone.now())
    assert not mailed(request.person, Purpose.ACCOMMODATION_REMINDER)  # the first email said it
    request.due_on += datetime.timedelta(days=20)
    request.save()
    for days in (0, 20, 20):
        remind_due(tour, timezone.now() + datetime.timedelta(days=days))
    assert mailed(request.person, Purpose.ACCOMMODATION_REMINDER) == 1
    request.refresh_from_db()
    request.due_on = timezone.localdate() - datetime.timedelta(days=4)
    request.save()
    remind_due(tour, timezone.now())
    request.refresh_from_db()
    assert request.state == State.FORM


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

        response = host_client.post(url(tour, "accommodation_blocks"), _blocks_post(rows.values()))

        assert response.status_code == 200, case  # the form again, with the error
        assert _setup(tour) == before, case


def test_a_single_block_is_the_default_and_a_new_block_can_start_inside_another(
    public_tournament, host_client
):
    page = url(public_tournament, "accommodation_blocks")

    host_client.post(page, _blocks_post([{"name": "Everyone", "beds": "4"}]))

    block = AccommodationBlock.objects.get()
    assert block.is_default
    form = host_client.get(f"{page}?inside={block.pk}").context["formset"].forms[-1]
    assert str(form["parent"].value()) == str(block.pk)


def test_saving_the_blocks_points_the_roles_and_a_deleted_block_hands_on_its_beds_and_people(
    tour, host_client, everyone
):
    referee, judge = RoleFactory(tournament=tour), RoleFactory(tournament=tour)
    page = url(tour, "accommodation_blocks")
    host_client.post(
        page,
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
        page,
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
    refereeing, judging = answered(member(tour, referee)), answered(member(tour, judge))
    confirm(refereeing, by=by)
    confirm(judging, by=by)
    judges = judging.block
    picked, unpicked = accepted(tour), accepted(tour)
    set_block(picked, referees.pk)
    set_block(unpicked, judges.pk)

    host_client.post(
        page,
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
    soccer = AccommodationBlock.objects.create(
        tournament=tour, name="Soccer", beds=6, address="1 Example Street", details="Shuttle"
    )
    block = AccommodationBlock.objects.create(tournament=tour, name="Referees", parent=soccer)
    role = RoleFactory(tournament=tour, name="Helper", accommodation_block=block)
    answered(member(tour, role))
    target = TournamentFactory(slug="next")

    copy_setup(tour, target)

    copied = AccommodationBlock.objects.filter(tournament=target)
    assert _setup(target) == _setup(tour)
    assert target.roles.get(name="Helper").accommodation_block == copied.get(name="Referees")
    assert copied.get(name="Soccer").address == "1 Example Street"
    assert not AccommodationRequest.objects.filter(person__tournament=target).exists()
