"""Beds after the first yes: a change to a confirmed bed is final at once; nights with beds of
their own; the beds asked for beside the allocated ones; a confirmed bed whose roles move to another
block; and what the LOC writes to volunteers."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile

from core.audience import to_values
from core.mail.models import Mailing, OutboundEmail
from core.people.accommodation import Ledger, NeedsConfirm, confirm, set_block
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalMode
from core.people.registration_models import RegistrationCase
from core.people.service import give_role, take_role
from core.scopes import staff_snapshot
from core.setup.todo import tournament_todo
from core.tests.factories import RoleFactory, UserFactory, loc_member
from core.tests.person_page_helpers import post_person_page
from core.tests.retract_helpers import signed_in
from core.tests.test_accommodation import _blocks_post, _row
from core.tests.test_accommodation import accepted as _accepted
from core.tests.test_accommodation import member as _member
from core.tests.test_accommodation import url as _url


def _block_items(tour, user):
    staff = staff_snapshot(user, tour)
    return {
        item.key: item
        for items in tournament_todo(tour, staff=staff, user=user).values()
        for item in items
        if item.key.startswith("volunteers:blocks:")
    }


pytestmark = pytest.mark.django_db

State = AccommodationRequest.State
THU, FRI, SAT = "2027-04-08", "2027-04-09", "2027-04-10"


@pytest.fixture
def tour(public_tournament):
    """Beds at an international tournament from Thu 8 to Sun 11 Apr 2027, so three nights,
    in one default block of two beds a night."""
    tour = public_tournament
    tour.start_date, tour.end_date = datetime.date(2027, 4, 8), datetime.date(2027, 4, 11)
    tour.accommodation_enabled, tour.approval_mode = True, ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["start_date", "end_date", "accommodation_enabled", "approval_mode"])
    AccommodationBlock.objects.create(
        tournament=tour, name="Everyone else", beds=2, is_default=True
    )
    return tour


def _bed(person, nights=(THU,)):
    """What ``person`` answered: a bed on ``nights``; their registration is complete."""
    RegistrationCase.objects.create(person=person, state=RegistrationCase.State.REGISTERED)
    return AccommodationRequest.objects.create(
        person=person, answer="needed", travel_mode="bus", nights=list(nights)
    )


def _confirmed(tour, nights):
    """A bed confirmed on ``nights``, its email sent."""
    bed = _bed(_accepted(tour), nights=nights)
    confirm(bed, by=UserFactory())
    mail.outbox.clear()
    return bed


def test_a_change_of_the_nights_is_final_at_once_and_mailed(tour):
    everyone = AccommodationBlock.objects.get(tournament=tour)
    bed = _confirmed(tour, [THU, FRI])

    confirm(bed, by=UserFactory(), nights=[FRI, SAT])

    taken = Ledger(tour).taken
    assert [taken[everyone.pk, night] for night in (THU, FRI, SAT)] == [0, 1, 1]
    bed.refresh_from_db()
    assert (bed.state, bed.confirmed_nights) == (State.CONFIRMED, [FRI, SAT])
    [sent] = mail.outbox
    assert sent.to == [bed.person.user.email]
    assert "2 nights: Fri 9 \u2013 Sun 11 Apr" in sent.body


def test_a_night_with_beds_of_its_own_holds_that_many_and_the_others_keep_the_usual(
    tour, host_client
):
    everyone = AccommodationBlock.objects.get(tournament=tour)
    data = _blocks_post([_row(everyone, nights_differ="on", **{f"night_{FRI}": "3"})])
    data |= {"accommodation_total_beds": "4", "nights_differ": "on", f"night_{SAT}": "1"}

    host_client.post(_url(tour, "accommodation_blocks"), data)

    everyone.refresh_from_db()
    tour.refresh_from_db()
    assert (everyone.night_beds, tour.accommodation_night_beds) == ({FRI: 3}, {SAT: 1})
    by = UserFactory()
    for _ in range(2):
        confirm(_bed(_accepted(tour), nights=[THU, FRI]), by=by)

    def over(night):
        try:
            confirm(_bed(_accepted(tour), nights=[night]), by=by)
        except NeedsConfirm as asked:
            return asked.lines
        return []

    assert [over(THU), over(FRI), over(SAT), over(SAT)] == [
        ["Everyone else, Thu 8 \u2013 Fri 9 Apr: 1 bed over (3 of 2)"],
        [],
        [],
        ["Total, Sat 10 \u2013 Sun 11 Apr: 1 bed over (2 of 1)"],
    ]


def test_the_beds_of_a_night_no_longer_offered_survive_a_save(tour, host_client):
    everyone = AccommodationBlock.objects.get(tournament=tour)
    past_the_end = "2027-04-11"
    everyone.night_beds = tour.accommodation_night_beds = {past_the_end: 1}
    everyone.save()
    tour.save()

    page = host_client.get(_url(tour, "accommodation_blocks")).content.decode()
    for name in (f"night_{past_the_end}", f"blocks-0-night_{past_the_end}"):
        assert f'name="{name}"' in page, name
    kept = {"nights_differ": "on", f"night_{past_the_end}": "1"}
    host_client.post(
        _url(tour, "accommodation_blocks"),
        _blocks_post([_row(everyone, name="Everyone", **kept)]) | kept,
    )

    everyone.refresh_from_db()
    tour.refresh_from_db()
    assert everyone.name == "Everyone"
    assert everyone.night_beds == tour.accommodation_night_beds == {past_the_end: 1}


def test_the_overview_shows_the_beds_asked_for_beside_the_allocated_ones(tour, host_client):
    _confirmed(tour, [THU])
    for _ in range(2):
        _bed(_accepted(tour), nights=[THU])

    block = Ledger(tour).rows()[0]
    page = host_client.get(_url(tour, "accommodation")).content.decode()

    assert [(cell.allocated, cell.pending, cell.free_after) for cell in block["cells"]] == [
        (1, 2, -1),
        (0, 0, 2),
        (0, 0, 2),
    ]
    assert "+2 pending, 1 over" in page


def _to_volunteers(*people) -> dict:
    """The compose form sent now to ``people``, ticked one by one in the volunteers section."""
    section = {"kind": "volunteers", "discipline": None, "all": False, "people": list(people)}
    return {
        "subject": "Your bed",
        "html_body": "<p>Hi</p>",
        "audience": to_values({"sections": [section]}),
        "handin": "any",
        "action": "send_now",
        "confirm_recipients": str(len(people)),
    }


def test_the_loc_without_mail_rights_writes_to_volunteers_but_saves_no_draft(tour, host_client):
    user = loc_member(tour)
    loc = signed_in(user)
    first, second = _accepted(tour), _accepted(tour)
    people = [first.pk, second.pk]

    sent = loc.post(_url(tour, "mail_compose"), _to_volunteers(*people))

    assert sent.url == _url(tour, "mail_compose")
    assert sorted(m.to[0] for m in mail.outbox) == sorted([first.email, second.email])
    assert (
        loc.post(
            _url(tour, "mail_compose"), _to_volunteers(people[0]) | {"action": "save_draft"}
        ).status_code
        == 403
    )
    assert not Mailing.objects.filter(status=Mailing.Status.DRAFT, subject="Your bed").exists()

    # The message is sent and logged like any other.
    sent = OutboundEmail.objects.get(to_email=first.email)
    assert (sent.status, sent.kind, sent.mailing.status, sent.mailing.created_by) == (
        OutboundEmail.Status.SENT,
        OutboundEmail.Kind.COMPOSE,
        Mailing.Status.SENT,
        user,
    )
    log = host_client.get(_url(tour, "mail_outgoing"), {"earlier": "1"}).context["past"]
    assert [(row.to, row.subject) for row in log if row.key == f"mail-{sent.pk}"] == [
        ([first.email], "Your bed")
    ]

    # It neither opens nor sends a draft.
    draft = Mailing.objects.create(
        tournament=tour,
        status=Mailing.Status.DRAFT,
        subject="Kept for mail.send",
        html_body="<p>Draft</p>",
        recipient_rule={"audience": {"sections": []}, "handin": "any", "items": [], "excluded": []},
        created_by=user,
    )
    mail.outbox.clear()
    page = loc.get(_url(tour, "mail_compose"), {"draft": draft.pk})
    loc.post(_url(tour, "mail_compose"), _to_volunteers(second.pk) | {"draft": draft.pk})
    assert "Kept for mail.send" not in page.content.decode()
    draft.refresh_from_db()
    assert (draft.status, draft.subject) == (Mailing.Status.DRAFT, "Kept for mail.send")
    assert [m.to for m in mail.outbox] == [[second.email]]


def test_the_audit_log_keeps_neither_the_note_of_a_decision_nor_a_ticket_s_name(
    tour, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    ticket = SimpleUploadedFile("Jane-Doe-LH123.pdf", b"%PDF-1.4", "application/pdf")
    bed = _bed(_accepted(tour), nights=[THU, FRI])
    ProofFile.objects.create(request=bed, file=ticket, original_name=ticket.name, size=ticket.size)
    bed.files.get().delete()

    confirm(bed, by=UserFactory(), nights=[FRI, SAT], note="Room 12 with Anna")

    bed.refresh_from_db()
    assert bed.decision_note == "Room 12 with Anna"
    logged = [f"{entry.object_repr} {entry.changes}" for entry in LogEntry.objects.all()]
    assert not [text for text in logged if "LH123" in text or "Room 12" in text]


def test_a_confirmed_bed_stays_in_its_block_when_the_roles_move_and_is_a_to_do(tour, host):
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=3)
    rescue = AccommodationBlock.objects.create(tournament=tour, name="Rescue", beds=3)
    roles = {
        block.name: RoleFactory(tournament=tour, name=block.name, accommodation_block=block)
        for block in (soccer, rescue)
    }
    person = _member(tour, roles["Soccer"])
    bed = _bed(person)
    confirm(bed, by=host)
    assert _block_items(tour, host) == {}

    take_role(person, roles["Soccer"])
    give_role(person, roles["Rescue"])

    bed.refresh_from_db()
    assert bed.block == soccer
    [item] = _block_items(tour, host).values()
    assert "Their bed is in Soccer, where it was confirmed; their roles name Rescue." in item.hint

    # Saving the bed again, the roles known, keeps it in Soccer with nothing to check.
    confirm(bed, by=host)
    bed.refresh_from_db()
    assert bed.block == soccer
    assert _block_items(tour, host) == {}


def test_a_block_whose_roles_changed_since_the_page_opened_is_not_saved(tour, host_client):
    everyone = AccommodationBlock.objects.get(tournament=tour)
    url = _url(tour, "accommodation_blocks")
    page = host_client.get(url).context
    data = _blocks_post([_row(everyone, name="Hall A")])
    data |= {
        "token": page["settings_form"]["token"].value(),
        "blocks-0-token": page["formset"].forms[0]["token"].value(),
    }
    role = RoleFactory(tournament=tour)
    role.accommodation_block = everyone
    role.save()

    response = host_client.post(url, data)

    assert response.status_code == 409
    everyone.refresh_from_db()
    assert everyone.name != "Hall A"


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
