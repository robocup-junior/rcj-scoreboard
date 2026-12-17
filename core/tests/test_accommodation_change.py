"""Beds after the first yes (Shape 4, sheets 19 and 20): a change the LOC makes to a confirmed
bed waits for the international side, which can only confirm it now, and is final on its own
after the hold hours; nights with beds of their own; the nights asked beside the beds taken;
and a bed the LOC confirmed whose roles move to another block."""

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from core.mail.models import OutboundEmail
from core.people.accommodation import Ledger, NeedsConfirm, Refused, confirm
from core.people.accommodation_change import confirm_change, settle_changes
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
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


def test_the_overview_shows_the_nights_asked_beside_the_beds_taken(tour, host_client):
    confirm(_bed(_accepted(tour), nights=[THU]), side=Side.LOCAL, by=UserFactory())
    for _ in range(2):
        _bed(_accepted(tour), nights=[THU])

    page = host_client.get(_url(tour, "accommodation")).content.decode()

    assert "+2 asked, 1 over" in page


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
