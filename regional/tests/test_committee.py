"""The board: entering a Major member by hand, and ending or removing that term."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import UserFactory
from regional import leagues
from regional.forms.committee import SeatByHandForm, default_end
from regional.models import BylawsVersion, Member, Seat
from regional.tests.factories import MemberFactory, RegionFactory, SeatFactory

pytestmark = pytest.mark.django_db

MAJOR_LEAGUE = leagues.MAJOR_LEAGUES[0].key


def _form(region, **data):
    filled = {
        "email": "",
        "name": "Ada",
        "affiliation": "A university",
        "role": Seat.Role.LEAGUE_REP,
        "league": MAJOR_LEAGUE,
        "starts_on": "2026-03-01",
        "ends_on": "",
        **data,
    }
    return SeatByHandForm(filled, region=region)


def test_entering_a_person_new_to_the_region_gives_them_a_profile_and_a_major_seat():
    region = RegionFactory()
    user = UserFactory()
    form = _form(region, email=user.email.upper())
    assert form.is_valid(), form.errors

    seat = form.save()

    assert Member.objects.get(region=region, user=user).name == "Ada"
    assert (seat.branch, seat.league, seat.by_hand) == (leagues.MAJOR, MAJOR_LEAGUE, True)
    assert seat.election is None
    # The default bylaws give a league representative two years.
    assert seat.ends_on == datetime.date(2028, 2, 29)


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"email": "nobody@example.org"}, "email"),
        ({"league": ""}, "league"),
        ({"name": ""}, "name"),
        ({"ends_on": "2026-02-01"}, "ends_on"),
    ],
)
def test_entry_is_refused(data, field):
    region = RegionFactory()
    known = UserFactory()

    form = _form(region, **{"email": known.email, **data})

    assert not form.is_valid()
    assert list(form.errors) == [field]


def test_person_with_a_profile_keeps_it_and_a_member_seat_has_no_league():
    member = MemberFactory(name="Grace")
    form = _form(
        member.region, email=member.user.email, name="", affiliation="", role=Seat.Role.MEMBER
    )
    assert form.is_valid(), form.errors

    seat = form.save()

    assert (seat.member, seat.league) == (member, "")
    assert Member.objects.filter(region=member.region).count() == 1


def test_default_end_follows_the_term_in_the_bylaws_in_force():
    region = RegionFactory()
    BylawsVersion.objects.create(
        region=region,
        number=1,
        settings={"rep_term_years": 1},
        text="",
        state=BylawsVersion.State.ADOPTED,
        proposed_by=region.created_by,
    )

    assert default_end(region, datetime.date(2026, 3, 1)) == datetime.date(2027, 2, 28)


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
