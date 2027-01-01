"""Who reaches what in a region: the circles of ``regional.access``. The circle each page asks
for is pinned in tests/test_urls.py; what somebody outside every region meets is in the access
matrix (core/tests/access_matrix_declarations/regional.py)."""

import datetime

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import UserFactory
from regional import access
from regional.models import Member, Region, Seat
from regional.tests.factories import (
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    SeatFactory,
    StandInTeamFactory,
)

pytestmark = pytest.mark.django_db

CIRCLES = [access.PUBLIC, access.PARTICIPANT, access.INSIDER, access.MANAGER, access.ADMIN]


def _person(region: Region, who: str):
    """An account that is ``who`` in ``region`` and nothing else."""
    user = UserFactory(is_superuser=who == "site admin")
    school = InstitutionFactory(region=region)
    yesterday = timezone.localdate() - datetime.timedelta(days=1)
    if who == "with a profile":
        MemberFactory(region=region, user=user)
    elif who == "asked to join the founders":
        MemberFactory(region=region, user=user, founder=Member.Founder.ASKED)
    elif who == "founder":
        MemberFactory(region=region, user=user, founder=Member.Founder.YES)
    elif who == "mentor":
        StandInTeamFactory(institution=school, mentor=user)
    elif who == "institution":
        InstitutionFactory(region=region, account=user)
    elif who == "board member":
        SeatFactory(member=MemberFactory(region=region, user=user))
    elif who == "chair":
        SeatFactory(member=MemberFactory(region=region, user=user), role=Seat.Role.CHAIR)
    elif who == "chair until yesterday":
        SeatFactory(
            member=MemberFactory(region=region, user=user), role=Seat.Role.CHAIR, left_on=yesterday
        )
    elif who == "founder of another region":
        MemberFactory(user=user, founder=Member.Founder.YES)
    return user


@pytest.mark.parametrize(
    ("who", "reaches"),
    [
        ("nobody here", 1),
        ("founder of another region", 1),
        ("with a profile", 2),
        ("asked to join the founders", 2),
        ("mentor", 2),
        ("institution", 2),
        ("chair until yesterday", 2),
        ("board member", 3),
        ("chair", 4),
        ("founder", 4),
        ("site admin", 5),
    ],
)
def test_each_circle_of_a_region_lies_inside_the_next(who, reaches):
    region = RegionFactory()
    user = _person(region, who)

    standing = access.standing(region, user)

    assert [circle for circle in CIRCLES if standing.allows(circle, region)] == CIRCLES[:reaches]


@pytest.mark.parametrize(
    ("state", "open_to_all"),
    [
        (Region.State.FOUNDING, True),
        (Region.State.CHECKED, True),
        (Region.State.DECLINED, False),
        (Region.State.ACCREDITED, True),
    ],
)
def test_a_region_is_public_from_the_start_unless_declined_and_then_only_its_public_pages(
    state, open_to_all
):
    region = RegionFactory(state=state)

    for visitor in (AnonymousUser(), UserFactory()):
        standing = access.standing(region, visitor)
        assert standing.allows(access.PUBLIC, region) is open_to_all
        assert not standing.allows(access.PARTICIPANT, region)


@pytest.mark.parametrize(
    ("state", "unofficial"),
    [(Region.State.FOUNDING, True), (Region.State.CHECKED, True), (Region.State.ACCREDITED, False)],
)
def test_the_public_page_of_a_region_being_founded_says_so_and_keeps_what_is_private(
    client, state, unofficial
):
    region = RegionFactory(
        state=state,
        name="Amber Hills",
        motivation="PRIVATE answer",
        participants="PRIVATE participants",
    )
    InstitutionFactory(
        region=region, name="PRIVATE school", letter_resources="PRIVATE letter", country="AT"
    )
    MemberFactory(region=region, name="PRIVATE Founder", founder=Member.Founder.YES)
    MemberFactory(region=region, name="PRIVATE Asked", founder=Member.Founder.ASKED)
    SeatFactory(
        member=MemberFactory(region=region, name="Open Chair", contact="PRIVATE contact"),
        role=Seat.Role.CHAIR,
    )
    SeatFactory(
        member=MemberFactory(
            region=region, name="Open Member", contact="open@example.org", contact_public=True
        )
    )

    page = client.get(reverse("regional:region", args=[region.slug])).content.decode()
    board = client.get(reverse("regional:committee", args=[region.slug])).content.decode()

    assert ("data-unofficial" in page) is unofficial
    for shown in ("Amber Hills", "Austria", "Open Chair", "Open Member", "open@example.org"):
        assert shown in page
    assert "PRIVATE" not in page + board


@pytest.mark.parametrize(("signed_in", "listed"), [(True, True), (False, False)])
def test_the_list_of_regions_shows_those_being_founded_to_people_who_are_signed_in(
    client, signed_in, listed
):
    RegionFactory(state=Region.State.FOUNDING, name="Amber Hills")
    RegionFactory(state=Region.State.DECLINED, name="Declined Dale")
    if signed_in:
        client.force_login(UserFactory())

    context = client.get(reverse("regional:index")).context

    assert [region.name for region in context.get("forming", [])] == (
        ["Amber Hills"] if listed else []
    )
    assert list(context["accredited"]) == []


def test_a_page_above_the_callers_circle_is_not_found():
    region = RegionFactory()
    participant = _person(region, "with a profile")

    found, _standing = access.region_for(participant, region.slug, access.PARTICIPANT)
    with pytest.raises(Http404):
        access.region_for(participant, region.slug, access.INSIDER)

    assert found == region
