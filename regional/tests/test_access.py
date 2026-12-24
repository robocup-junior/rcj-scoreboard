"""Who reaches what in a region: the circles of ``regional.access``. The circle each page asks
for is pinned in tests/test_urls.py; what somebody outside every region meets is in the access
matrix (core/tests/access_matrix_declarations/regional.py)."""

import datetime

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import Http404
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
        ("nobody here", 0),
        ("founder of another region", 0),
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
        (Region.State.FOUNDING, False),
        (Region.State.ADMITTED, False),
        (Region.State.DECLINED, False),
        (Region.State.ACCREDITED, True),
    ],
)
def test_a_region_is_public_once_it_is_accredited_and_then_only_its_public_pages(
    state, open_to_all
):
    region = RegionFactory(state=state)

    for visitor in (AnonymousUser(), UserFactory()):
        standing = access.standing(region, visitor)
        assert standing.allows(access.PUBLIC, region) is open_to_all
        assert not standing.allows(access.PARTICIPANT, region)


def test_a_page_above_the_callers_circle_is_not_found():
    region = RegionFactory()
    participant = _person(region, "with a profile")

    found, _standing = access.region_for(participant, region.slug, access.PARTICIPANT)
    with pytest.raises(Http404):
        access.region_for(participant, region.slug, access.INSIDER)

    assert found == region
