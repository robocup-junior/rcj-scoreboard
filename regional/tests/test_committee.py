"""The board: inviting a member by hand, and ending or removing a term entered by hand."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regional import leagues
from regional.forms.committee import SeatInviteForm
from regional.models import Seat
from regional.tests.factories import RegionFactory, SeatFactory

pytestmark = pytest.mark.django_db

MAJOR_LEAGUE = leagues.MAJOR_LEAGUES[0].key


def _form(region, **data):
    filled = {
        "email": "grace@example.org",
        "role": Seat.Role.LEAGUE_REP,
        "league": MAJOR_LEAGUE,
        "starts_on": "2026-03-01",
        **data,
    }
    return SeatInviteForm(filled, region=region)


@pytest.mark.parametrize(
    ("whole_board", "data", "seat"),
    [
        # A region founded here gives only Major seats by hand.
        (False, {}, (Seat.Role.LEAGUE_REP, leagues.MAJOR, MAJOR_LEAGUE)),
        (
            False,
            {"role": Seat.Role.MEMBER, "branch": leagues.JUNIOR},
            (Seat.Role.MEMBER, leagues.MAJOR, ""),
        ),
        (False, {"role": Seat.Role.CHAIR}, None),
        (False, {"league": ""}, None),
        (False, {"league": "junior-soccer"}, None),
        (False, {"email": "not an address"}, None),
        # One added with its committee enters every seat.
        (
            True,
            {"role": Seat.Role.CHAIR, "branch": leagues.JUNIOR},
            (Seat.Role.CHAIR, leagues.JUNIOR, ""),
        ),
        (
            True,
            {"branch": leagues.JUNIOR, "league": "junior-soccer"},
            (Seat.Role.LEAGUE_REP, leagues.JUNIOR, "junior-soccer"),
        ),
        (True, {"branch": leagues.JUNIOR}, None),  # a Major league for a Junior seat
    ],
)
def test_the_seats_a_region_gives_by_hand(whole_board, data, seat):
    region = RegionFactory(added_with_committee=whole_board)

    form = _form(region, **data)

    assert form.is_valid() is (seat is not None), form.errors
    if seat:
        assert tuple(form.seat()[name] for name in ("role", "branch", "league")) == seat


def test_a_term_entered_by_hand_can_be_removed_before_its_first_day(admin_client):
    first_day = timezone.localdate() + datetime.timedelta(days=10)
    seat = SeatFactory(starts_on=first_day, ends_on=first_day + datetime.timedelta(days=365))
    url = reverse("regional:seat_end", kwargs={"slug": seat.region.slug, "pk": seat.pk})
    board = reverse("regional:committee", kwargs={"slug": seat.region.slug})

    offered = url in admin_client.get(board).content.decode()
    admin_client.post(url, {"action": "remove"})

    assert offered
    assert not Seat.objects.filter(pk=seat.pk).exists()


def test_remove_does_not_end_a_term_that_started_after_the_page_was_drawn(admin_client):
    seat = SeatFactory()  # running: its first day has come since "Remove" was offered
    url = reverse("regional:seat_end", kwargs={"slug": seat.region.slug, "pk": seat.pk})

    admin_client.post(url, {"action": "remove"})

    seat.refresh_from_db()
    assert seat.is_current()


@pytest.mark.parametrize(("by_hand", "ended"), [(True, True), (False, False)])
def test_only_a_seat_entered_by_hand_can_be_ended(admin_client, by_hand, ended):
    seat = SeatFactory(by_hand=by_hand)
    url = reverse("regional:seat_end", kwargs={"slug": seat.region.slug, "pk": seat.pk})

    admin_client.post(url, {"action": "end"})

    seat.refresh_from_db()
    assert seat.is_current() is not ended
