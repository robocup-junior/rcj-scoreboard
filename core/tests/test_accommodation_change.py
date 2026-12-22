"""Beds after the first yes (Shape 4, sheets 19 and 20): a change the LOC makes to a confirmed
bed waits for the international side, which can only confirm it now, and is final on its own
after the hold hours, but a change of only the block is final at once and opens a message to
the volunteer; nights with beds of their own; the beds pending confirmation beside the
allocated ones; and a bed the LOC confirmed whose roles move to another block."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from core.audience import to_values
from core.mail.models import Mailing, OutboundEmail
from core.people.accommodation import Ledger, NeedsConfirm, Refused, confirm
from core.people.accommodation_change import confirm_change, settle_changes
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.applications import peer_sports
from core.people.approval_models import ApprovalMode, Side
from core.people.service import give_role, take_role
from core.tests.factories import RoleFactory, UserFactory
from core.tests.retract_helpers import signed_in
from core.tests.test_accommodation import (
    _accepted,
    _bed,
    _block_items,
    _blocks_post,
    _in_group,
    _member,
    _row,
    _url,
)

pytestmark = pytest.mark.django_db

State = AccommodationRequest.State
THU, FRI, SAT = "2027-04-08", "2027-04-09", "2027-04-10"


@pytest.fixture
def tour(public_tournament):
    """Beds on both sides from Thu 8 to Sat 10 Apr 2027, so three nights (the last until Sun 11),
    in one default block of two beds a night."""
    tour = public_tournament
    tour.start_date, tour.end_date = datetime.date(2027, 4, 8), datetime.date(2027, 4, 10)
    tour.accommodation_enabled, tour.approval_mode = True, ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["start_date", "end_date", "accommodation_enabled", "approval_mode"])
    AccommodationBlock.objects.create(
        tournament=tour, name="Everyone else", beds=2, is_default=True
    )
    return tour


def _confirmed(tour, nights):
    """A bed both sides confirmed on ``nights``, its e-mail sent."""
    bed = _bed(_accepted(tour), nights=nights)
    for side in (Side.INTERNATIONAL, Side.LOCAL):
        confirm(bed, side=side, by=UserFactory())
    mail.outbox.clear()
    return bed


def _change_mails(bed):
    return list(
        OutboundEmail.objects.filter(dedupe_key__startswith=f"accommodation-change:{bed.pk}:")
    )


def test_a_change_takes_its_beds_at_once_and_is_final_on_its_own_after_the_hold_hours(tour):
    everyone = AccommodationBlock.objects.get(tournament=tour)
    bed = _confirmed(tour, [THU, FRI])

    assert not confirm(bed, side=Side.LOCAL, by=UserFactory(), nights=[FRI, SAT]).final

    taken = Ledger(tour).taken
    assert [taken[everyone.pk, night] for night in (THU, FRI, SAT)] == [0, 1, 1]
    bed.refresh_from_db()
    assert (bed.state, bed.confirmed_nights, bed.change_nights) == (
        State.CONFIRMED,
        [THU, FRI],
        [FRI, SAT],
    )
    final = bed.changed_at + datetime.timedelta(hours=tour.approval_hold_hours)
    assert settle_changes(tour, final - datetime.timedelta(minutes=1)) == 0
    assert _change_mails(bed) == []

    assert settle_changes(tour, final) == 1
    assert settle_changes(tour, final) == 0

    bed.refresh_from_db()
    assert (bed.confirmed_nights, bed.changed_at) == ([FRI, SAT], None)
    [sent] = _change_mails(bed)
    assert sent.to_email == bed.person.user.email
    assert "is confirmed for 2 nights: Fri 9 \u2013 Sun 11 Apr." in sent.html_body


def test_the_international_side_cannot_stop_a_change_only_confirm_it_now(tour):
    bed = _confirmed(tour, [THU, FRI])
    by = UserFactory()
    confirm(bed, side=Side.LOCAL, by=by, nights=[THU])

    with pytest.raises(Refused, match="Only the LOC can change it now"):
        confirm(bed, side=Side.INTERNATIONAL, by=by, nights=[THU, FRI])
    with pytest.raises(Refused, match="Only the international side confirms"):
        confirm_change(bed, side=Side.LOCAL, by=by)
    signed_in(_in_group(tour, Side.INTERNATIONAL)).post(
        _url(tour, "accommodation"), {"request": bed.pk, "action": "confirm_change"}
    )

    bed.refresh_from_db()
    assert (bed.confirmed_nights, bed.changed_at) == ([THU], None)
    [sent] = mail.outbox
    assert "is confirmed for 1 night: Thu 8 \u2013 Fri 9 Apr." in sent.body
    assert settle_changes(tour, timezone.now() + datetime.timedelta(days=30)) == 0


def test_the_loc_takes_a_change_back_by_saving_the_confirmed_nights_again(tour):
    bed = _confirmed(tour, [THU, FRI])
    by = UserFactory()
    confirm(bed, side=Side.LOCAL, by=by, nights=[THU])

    assert confirm(bed, side=Side.LOCAL, by=by, nights=[THU, FRI]).final

    bed.refresh_from_db()
    assert (bed.confirmed_nights, bed.change_nights, bed.changed_at) == ([THU, FRI], [], None)
    assert settle_changes(tour, timezone.now() + datetime.timedelta(days=30)) == 0
    assert mail.outbox == []


@pytest.mark.parametrize("first", [Side.LOCAL, Side.INTERNATIONAL])
def test_a_shorter_stay_is_only_proposed_until_both_sides_agree(tour, host_client, first):
    bed = _bed(_accepted(tour), nights=[THU, FRI, SAT])
    volunteer = signed_in(bed.person.user)
    own = _url(tour, "volunteer_accommodation")
    decision = _url(tour, "accommodation_confirm", pk=bed.person.pk)
    confirm(bed, side=first, by=UserFactory(), nights=[THU, FRI])

    assert "Thu 8 \u2013 Sat 10" not in volunteer.get(own).content.decode()
    staff = host_client.get(decision).context
    assert not staff["confirmed"]
    assert staff["proposed"] == "Thu 8 \u2013 Sat 10"

    other = Side.INTERNATIONAL if first == Side.LOCAL else Side.LOCAL
    confirm(bed, side=other, by=UserFactory())
    assert volunteer.get(own).context["confirmed"] == "Thu 8 \u2013 Sat 10 Apr"

    confirm(bed, side=Side.LOCAL, by=UserFactory(), nights=[FRI, SAT])
    assert volunteer.get(own).context["confirmed"] == "Thu 8 \u2013 Sat 10 Apr"
    staff = host_client.get(decision).context
    assert staff["confirmed"] == "Thu 8 \u2013 Sat 10"
    assert staff["change"] == "Fri 9 \u2013 Sun 11"


def test_the_volunteer_sees_only_the_final_nights_while_a_change_waits(tour):
    bed = _confirmed(tour, [THU, FRI, SAT])
    confirm(bed, side=Side.LOCAL, by=UserFactory(), nights=[THU])
    page = signed_in(bed.person.user)
    url = _url(tour, "volunteer_accommodation")

    assert "Confirmed:" not in page.get(url).content.decode()

    settle_changes(tour, timezone.now() + datetime.timedelta(hours=tour.approval_hold_hours))

    said = "Confirmed: Thu 8 \u2013 Fri 9 Apr. You asked for Thu 8 \u2013 Sun 11 Apr."
    assert said in page.get(url).content.decode()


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
        confirm(_bed(_accepted(tour), nights=[THU, FRI]), side=Side.LOCAL, by=by)

    def over(night):
        try:
            confirm(_bed(_accepted(tour), nights=[night]), side=Side.LOCAL, by=by)
        except NeedsConfirm as asked:
            return asked.lines
        return []

    assert [over(THU), over(FRI), over(SAT), over(SAT)] == [
        ["Everyone else, Thu 8 \u2013 Fri 9 Apr: 1 bed over (3 of 2)"],
        [],
        [],
        ["Total, Sat 10 \u2013 Sun 11 Apr: 1 bed over (2 of 1)"],
    ]


def test_the_overview_shows_the_beds_pending_confirmation_beside_the_allocated_ones(
    tour, host_client
):
    _confirmed(tour, [THU])
    confirm(_bed(_accepted(tour), nights=[THU]), side=Side.LOCAL, by=UserFactory())
    _bed(_accepted(tour), nights=[THU])
    confirm(_confirmed(tour, [FRI]), side=Side.LOCAL, by=UserFactory(), nights=[SAT])

    block = Ledger(tour).rows()[0]
    page = host_client.get(_url(tour, "accommodation")).content.decode()

    # Thu: one final bed, one confirmed by the LOC only and one asked; Sat: the waiting change.
    assert [(cell.allocated, cell.pending, cell.free_after) for cell in block["cells"]] == [
        (1, 2, -1),
        (0, 0, 2),
        (0, 1, 1),
    ]
    assert "+2 pending confirmation, 1 over" in page
    assert "+1 pending confirmation, 1 free after" in page


def test_a_change_of_only_the_block_is_final_at_once_and_opens_a_message_to_the_volunteer(
    tour, host_client
):
    everyone = AccommodationBlock.objects.get(tournament=tour)
    judges = AccommodationBlock.objects.create(tournament=tour, name="Judges", beds=2)
    bed = _confirmed(tour, [THU, FRI])
    post = {"decision": "change", "block": str(judges.pk), "nights": [THU, FRI]}

    response = host_client.post(_url(tour, "accommodation_confirm", pk=bed.person.pk), post)

    bed.refresh_from_db()
    assert (bed.block_id, bed.confirmed_nights, bed.changed_at) == (judges.pk, [THU, FRI], None)
    assert (mail.outbox, _change_mails(bed)) == ([], [])
    assert response.url == f"{_url(tour, 'mail_compose')}?bed_moved={bed.pk}&was={everyone.pk}"
    initial = host_client.get(response.url).context["form"].initial
    assert initial["audience"]["sections"] == [
        {"kind": "volunteers", "discipline": None, "all": False, "people": [bed.person.pk]}
    ]
    assert "was in Everyone else and is now in Judges" in initial["html_body"]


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


def test_the_loc_without_mail_rights_writes_to_the_volunteer_whose_bed_moved(tour):
    everyone = AccommodationBlock.objects.get(tournament=tour)
    judges = AccommodationBlock.objects.create(tournament=tour, name="Judges", beds=2)
    bed = _confirmed(tour, [THU])
    loc = signed_in(_in_group(tour, Side.LOCAL))
    post = {"decision": "change", "block": str(judges.pk), "nights": [THU]}

    response = loc.post(_url(tour, "accommodation_confirm", pk=bed.person.pk), post)

    assert response.url == f"{_url(tour, 'mail_compose')}?bed_moved={bed.pk}&was={everyone.pk}"
    page = loc.get(response.url)
    initial = page.context["form"].initial
    assert "was in Everyone else and is now in Judges" in initial["html_body"]
    assert "Save as draft" not in page.content.decode()
    sent = loc.post(_url(tour, "mail_compose"), _to_volunteers(bed.person.pk))
    assert sent.url == _url(tour, "mail_compose")
    assert [m.to for m in mail.outbox] == [[bed.person.email]]


def test_the_loc_without_mail_rights_writes_to_a_group_of_volunteers_but_saves_no_draft(tour):
    loc = signed_in(_in_group(tour, Side.LOCAL))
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
    assert not Mailing.objects.filter(status=Mailing.Status.DRAFT).exists()


def test_the_loc_s_message_is_sent_and_logged_like_any_other(tour, host_client):
    user = _in_group(tour, Side.LOCAL)
    volunteer = _accepted(tour)

    signed_in(user).post(_url(tour, "mail_compose"), _to_volunteers(volunteer.pk))

    sent = OutboundEmail.objects.get(to_email=volunteer.email)
    assert (sent.status, sent.kind, sent.mailing.status, sent.mailing.created_by) == (
        OutboundEmail.Status.SENT,
        OutboundEmail.Kind.COMPOSE,
        Mailing.Status.SENT,
        user,
    )
    log = host_client.get(_url(tour, "mail_outgoing"), {"earlier": "1"}).context["past"]
    assert [(row.to, row.subject) for row in log if row.key == f"mail-{sent.pk}"] == [
        ([volunteer.email], "Your bed")
    ]


def test_the_loc_without_mail_rights_neither_opens_nor_sends_a_draft(tour):
    user = _in_group(tour, Side.LOCAL)
    loc, volunteer = signed_in(user), _accepted(tour)
    draft = Mailing.objects.create(
        tournament=tour,
        status=Mailing.Status.DRAFT,
        subject="Kept for mail.send",
        html_body="<p>Draft</p>",
        recipient_rule={"audience": {"sections": []}, "handin": "any", "items": [], "excluded": []},
        created_by=user,
    )

    page = loc.get(_url(tour, "mail_compose"), {"draft": draft.pk})
    loc.post(_url(tour, "mail_compose"), _to_volunteers(volunteer.pk) | {"draft": draft.pk})

    assert "Kept for mail.send" not in page.content.decode()
    draft.refresh_from_db()
    assert (draft.status, draft.subject) == (Mailing.Status.DRAFT, "Kept for mail.send")
    assert [m.to for m in mail.outbox] == [[volunteer.email]]


def test_the_audit_log_keeps_neither_a_waiting_change_s_note_nor_a_ticket_s_name(
    tour, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    ticket = SimpleUploadedFile("Jane-Doe-LH123.pdf", b"%PDF-1.4", "application/pdf")
    bed = _bed(_accepted(tour), nights=[THU, FRI], uploads=[ticket])
    bed.files.get().delete()
    for side in (Side.INTERNATIONAL, Side.LOCAL):
        confirm(bed, side=side, by=UserFactory())

    confirm(bed, side=Side.LOCAL, by=UserFactory(), nights=[FRI, SAT], note="Room 12 with Anna")

    bed.refresh_from_db()
    assert bed.change_note == "Room 12 with Anna"
    logged = [f"{entry.object_repr} {entry.changes}" for entry in LogEntry.objects.all()]
    assert not [text for text in logged if "LH123" in text or "Room 12" in text]


@pytest.mark.parametrize("who", ["peer approver", "international approver", "loc without beds"])
def test_nobody_else_without_mail_rights_opens_send_a_message(tour, who):
    if who == "peer approver":
        tour.volunteers_may_decide_requests = True
        tour.save(update_fields=["volunteers_may_decide_requests"])
        user = _member(tour, RoleFactory(tournament=tour, sport="soccer")).user
        assert peer_sports(user, tour)
    elif who == "international approver":
        user = _in_group(tour, Side.INTERNATIONAL)
    else:  # the LOC is those who confirm beds for the local side, so only while beds are offered
        tour.accommodation_enabled = False
        tour.save(update_fields=["accommodation_enabled"])
        user = _in_group(tour, Side.LOCAL)
    client, to_one = signed_in(user), _to_volunteers(_accepted(tour).pk)

    assert client.get(_url(tour, "mail_compose")).status_code == 403
    assert client.post(_url(tour, "mail_compose"), to_one).status_code == 403
    assert client.post(_url(tour, "mail_recipients"), to_one).status_code == 403
    assert mail.outbox == []


@pytest.mark.parametrize("sides", [[Side.LOCAL], [Side.INTERNATIONAL, Side.LOCAL]])
def test_a_bed_the_loc_confirmed_stays_in_its_block_when_the_roles_move_and_is_a_to_do(
    tour, host, sides
):
    soccer = AccommodationBlock.objects.create(tournament=tour, name="Soccer", beds=3)
    rescue = AccommodationBlock.objects.create(tournament=tour, name="Rescue", beds=3)
    roles = {
        block.name: RoleFactory(tournament=tour, name=block.name, accommodation_block=block)
        for block in (soccer, rescue)
    }
    person = _member(tour, roles["Soccer"])
    bed = _bed(person)
    for side in sides:
        confirm(bed, side=side, by=host)
    assert _block_items(tour, host) == {}

    take_role(person, roles["Soccer"])
    give_role(person, roles["Rescue"])

    bed.refresh_from_db()
    assert bed.block == soccer
    [item] = _block_items(tour, host).values()
    assert "Their bed is in Soccer, where the LOC confirmed it; their roles name Rescue." in (
        item.hint
    )

    # The LOC saving the bed again, the roles known, keeps it in Soccer with nothing to check.
    confirm(bed, side=Side.LOCAL, by=host)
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
