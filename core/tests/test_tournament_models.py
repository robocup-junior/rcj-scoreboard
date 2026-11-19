"""RegionAdmin, Tournament and TournamentMembership models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import JoinLink, normalize_join_code
from core.tests.factories import (
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    VolunteerRequestFactory,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "field, overrides",
    [
        ("timezone", {"timezone": "../etc/passwd"}),
        ("region", {"region": "atlantis"}),
    ],
)
def test_tournament_full_clean_rejects(field, overrides):
    tournament = TournamentFactory.build(**overrides)
    with pytest.raises(ValidationError) as exc:
        tournament.full_clean()
    assert field in exc.value.message_dict


@pytest.mark.parametrize("role", ["host", "invalid_role"])
def test_membership_role_validation(role):
    membership = TournamentMembershipFactory.build(
        user=UserFactory(), tournament=TournamentFactory(), role=role
    )
    if role in ("editor", "invalid_role"):
        with pytest.raises(ValidationError, match="role"):
            membership.full_clean()
    else:
        membership.full_clean()


class TestJoinCode:
    def test_a_tournament_may_have_several_links(self):
        tournament = TournamentFactory()
        one = JoinLink.create_for(tournament, label="Referees")
        two = JoinLink.create_for(tournament, label="Helpers Saturday")
        assert one.code != two.code
        assert list(tournament.join_links.all()) == [one, two]

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("abcd2345", "ABCD2345"),
            (" abcd-2345 ", "ABCD2345"),
            ("ABCD 2345", "ABCD2345"),
            ("ABCD234", None),
            ("ABCD23456", None),
            ("ABCD2340", None),  # 0 is not in the alphabet
            ("", None),
            (None, None),
        ],
    )
    def test_normalize(self, raw, expected):
        assert normalize_join_code(raw) == expected


class TestVolunteerRequest:
    def test_one_pending_request_per_user_and_tournament(self):
        req = VolunteerRequestFactory()
        with pytest.raises(IntegrityError):
            VolunteerRequestFactory(user=req.user, tournament=req.tournament)

    @pytest.mark.parametrize("status", ["approved", "denied"])
    def test_a_decided_request_allows_a_new_one(self, status):
        req = VolunteerRequestFactory(status=status)
        VolunteerRequestFactory(user=req.user, tournament=req.tournament)
        VolunteerRequestFactory(user=req.user, tournament=req.tournament, status=status)
        assert req.user.volunteer_requests.count() == 3


@pytest.mark.parametrize(
    ("overrides", "accepts"),
    [
        ({"is_public": True}, True),
        ({"is_public": False}, False),
        ({"is_public": True, "accept_volunteer_requests": False}, False),
        ({"is_public": True, "is_archived": True}, False),
    ],
)
def test_accepts_volunteer_requests(overrides, accepts):
    assert TournamentFactory(**overrides).accepts_volunteer_requests is accepts
