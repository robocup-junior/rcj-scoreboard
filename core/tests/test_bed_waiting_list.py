"""The waiting list for a bed (``core.people.accommodation_waiting_list.waitlist``): who puts a
request there, the e-mail, the order, what it holds, how it leaves the list and what the volunteer sees."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse

from core.models import tournament_tz
from core.people.accommodation import (
    Ledger,
    Refused,
    confirm,
    decline,
    offered_nights,
    save_request,
    send_back,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.accommodation_waiting_list import waitlist
from core.people.approval_models import ApprovalMode, Side
from core.people.checklist import checklist
from core.people.models import Person
from core.tests.factories import PersonFactory, UserFactory, group_member
from core.tests.retract_helpers import signed_in

pytestmark = pytest.mark.django_db

State = AccommodationRequest.State


@pytest.fixture
def tour(public_tournament):
    """Beds offered: one bed per night."""
    public_tournament.accommodation_enabled = True
    public_tournament.save(update_fields=["accommodation_enabled"])
    AccommodationBlock.objects.create(
        tournament=public_tournament, name="Everyone else", beds=1, is_default=True
    )
    return public_tournament


@pytest.fixture
def international(tour):
    tour.approval_mode = ApprovalMode.INTERNATIONAL
    tour.save(update_fields=["approval_mode"])
    return tour


def _keys(tour):
    return [night.key for night in offered_nights(tour)]


def _save(person, nights):
    return save_request(
        person, nights=nights, note="", proof_link="", proof_note="", uploads=[], remove=[]
    )[0]


def _bed(tour, **fields):
    person = PersonFactory(
        tournament=tour, status=Person.Status.APPROVED, user=UserFactory(), **fields
    )
    return _save(person, _keys(tour)[:1])


def _overview(tour):
    return reverse("tournament:accommodation", kwargs={"slug": tour.slug})


def _post(client, bed, action, **data):
    url = _overview(bed.person.tournament)
    return client.post(url, {"request": bed.pk, "action": action, "next": url, **data})


def test_a_request_goes_on_the_list_with_one_mail_and_leaves_the_application_alone(
    tour, host_client
):
    bed = _bed(tour)

    _post(host_client, bed, "waitlist")

    bed.refresh_from_db()
    bed.person.refresh_from_db()
    assert (bed.state, bed.person.status) == (State.WAITLISTED, Person.Status.APPROVED)
    assert [(m.to, "waiting list" in m.subject) for m in mail.outbox] == [
        ([bed.person.user.email], True)
    ]


def test_an_old_page_does_not_undo_a_yes_given_meanwhile(international, host_client):
    bed = _bed(international)
    [row] = host_client.get(_overview(international)).context["rows"]
    confirm(bed, side=Side.INTERNATIONAL, by=UserFactory())

    response = _post(host_client, bed, "waitlist", token=row["token"])

    bed.refresh_from_db()
    assert (response.status_code, bed.state) == (409, State.CONFIRMED_INTERNATIONAL)
    assert mail.outbox == []
    [row] = response.context["rows"]
    _post(host_client, bed, "waitlist", token=row["token"])
    bed.refresh_from_db()
    assert bed.state == State.WAITLISTED


def test_the_longest_wait_comes_first_and_holds_no_bed(tour, host_client):
    newer, older = _bed(tour, last_name="Aaron"), _bed(tour, last_name="Zoe")
    asked = _bed(tour, last_name="Miller")
    for bed in (older, newer):
        waitlist(bed, side=Side.LOCAL, by=UserFactory())
        bed.refresh_from_db()
    older.decided_at = newer.decided_at - datetime.timedelta(days=3)
    older.save(update_fields=["decided_at"])

    context = host_client.get(_overview(tour)).context

    assert [row["request"] for row in context["listed"]] == [older, newer]
    assert [row["request"] for row in context["rows"]] == [asked]
    ledger = Ledger(tour)
    assert sum(ledger.taken.values()) == 0
    assert sum(ledger.pending.values()) == 1, "only the request nobody decided"


@pytest.mark.parametrize("side", [Side.LOCAL, Side.INTERNATIONAL])
def test_either_side_puts_a_request_on_the_list(international, side):
    tour = international
    bed = _bed(tour)
    client = signed_in(group_member(tour, side))

    _post(client, bed, "waitlist")

    bed.refresh_from_db()
    assert bed.state == State.WAITLISTED


def test_the_list_takes_back_the_yes_of_the_other_side(international):
    bed = _bed(international)
    confirm(bed, side=Side.INTERNATIONAL, by=UserFactory())

    waitlist(bed, side=Side.LOCAL, by=UserFactory())

    bed.refresh_from_db()
    assert bed.state == State.WAITLISTED
    assert sum(Ledger(international).taken.values()) == 0
    confirm(bed, side=Side.LOCAL, by=UserFactory())
    bed.refresh_from_db()
    assert bed.state == State.CONFIRMED_LOCAL, "the international side is asked again"


def test_a_bed_already_decided_or_listed_does_not_go_on_the_list(tour):
    by = UserFactory()
    for decide, extra in (
        (confirm, {}),
        (decline, {}),
        (send_back, {"note": "Which day?"}),
        (waitlist, {}),
    ):
        bed = _bed(tour)
        decide(bed, side=Side.LOCAL, by=by, **extra)
        bed.refresh_from_db()
        kept = (bed.state, bed.decided_at)
        sent = len(mail.outbox)

        with pytest.raises(Refused):
            waitlist(bed, side=Side.LOCAL, by=by)

        bed.refresh_from_db()
        assert (bed.state, bed.decided_at) == kept
        assert len(mail.outbox) == sent


def test_a_request_is_put_back_from_the_list(tour, host_client):
    bed = _bed(tour)
    waitlist(bed, side=Side.LOCAL, by=UserFactory())

    _post(host_client, bed, "undo")

    bed.refresh_from_db()
    assert bed.state == State.ASKED
    assert len(mail.outbox) == 1, "only the mail about the list"


def _decline_url(bed):
    return reverse(
        "tournament:accommodation_decline",
        kwargs={"slug": bed.person.tournament.slug, "pk": bed.person.pk},
    )


@pytest.mark.parametrize("action", ["send", "skip"])
def test_declining_a_bed_offers_the_email_first(tour, host_client, action):
    bed = _bed(tour)
    page = host_client.get(_decline_url(bed)).context
    bed.refresh_from_db()
    assert (bed.state, len(mail.outbox)) == (State.ASKED, 0), "opening the page decides nothing"

    host_client.post(
        _decline_url(bed),
        {
            "action": action,
            "token": page["token"],
            "subject": page["subject"],
            "body": page["body"] + "<p>The hall is closed.</p>",
        },
    )

    bed.refresh_from_db()
    assert bed.state == State.DECLINED
    sent = [(m.to, "The hall is closed." in m.alternatives[0][0]) for m in mail.outbox]
    assert sent == ([([bed.person.user.email], True)] if action == "send" else [])


def test_a_bed_is_not_declined_from_an_old_page_or_without_a_text(tour, host_client):
    bed = _bed(tour)
    page = host_client.get(_decline_url(bed)).context
    posted = {"action": "send", "token": page["token"], "subject": "Sorry", "body": " "}

    empty = host_client.post(_decline_url(bed), posted)
    bed.refresh_from_db()
    assert (empty.context["subject"], bed.state) == ("Sorry", State.ASKED)

    confirm(bed, side=Side.LOCAL, by=UserFactory())
    sent = len(mail.outbox)
    old = host_client.post(_decline_url(bed), {**posted, "body": "<p>My own words</p>"})
    bed.refresh_from_db()
    assert (old.status_code, bed.state, len(mail.outbox)) == (409, State.CONFIRMED, sent)
    assert old.context["body"] == "<p>My own words</p>"


def test_the_international_side_cannot_decline_a_bed_the_loc_confirmed(international):
    bed = _bed(international)
    confirm(bed, side=Side.INTERNATIONAL, by=UserFactory())
    bed.refresh_from_db()
    confirm(bed, side=Side.LOCAL, by=UserFactory())
    sent = len(mail.outbox)
    client = signed_in(group_member(international, Side.INTERNATIONAL))

    assert client.get(_decline_url(bed)).status_code == 302

    bed.refresh_from_db()
    assert (bed.state, len(mail.outbox)) == (State.CONFIRMED, sent)


def test_a_bed_is_confirmed_from_the_list(tour, host_client):
    bed = _bed(tour)
    waitlist(bed, side=Side.LOCAL, by=UserFactory())
    row = host_client.get(_overview(tour)).context["listed"][0]
    assert row["can_confirm"]

    url = reverse(
        "tournament:accommodation_confirm", kwargs={"slug": tour.slug, "pk": bed.person.pk}
    )
    page = host_client.get(url)
    host_client.post(
        url,
        {
            "decision": "approve",
            "nights": bed.nights,
            "block": page.context["form"]["block"].value() or "",
        },
    )

    bed.refresh_from_db()
    assert (bed.state, bed.confirmed_nights) == (State.CONFIRMED, bed.nights)
    assert len(mail.outbox) == 2


def test_new_nights_keep_the_place_on_the_list(tour):
    bed = _bed(tour)
    waitlist(bed, side=Side.LOCAL, by=UserFactory())
    bed.refresh_from_db()
    since = bed.decided_at
    person = Person.objects.get(pk=bed.person.pk)

    _save(person, _keys(tour)[:2])

    bed.refresh_from_db()
    assert (bed.state, bed.decided_at, bed.nights) == (
        State.WAITLISTED,
        since,
        _keys(tour)[:2],
    )


def test_the_volunteer_sees_since_when_they_wait(tour):
    bed = _bed(tour)
    waitlist(bed, side=Side.LOCAL, by=UserFactory())
    bed.refresh_from_db()
    since = bed.decided_at.astimezone(tournament_tz(tour))
    user = bed.person.user

    step = next(row for row in checklist(tour, user) if row["step"].key == "accommodation")
    page = signed_in(user).get(reverse("tournament:volunteer_form", kwargs={"slug": tour.slug}))

    assert step["state"] == "waiting"
    assert f"{since:%H:%M %Z}" in str(step["detail"]), "the time names its zone"
    assert 'id="accommodation-waiting-list"' in page.content.decode()
