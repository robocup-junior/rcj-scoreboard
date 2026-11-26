"""RegionAdmin, Tournament and TournamentMembership models."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import (
    JOIN_CODE_ALPHABET,
    JoinLink,
    Tournament,
    VolunteerRequest,
    normalize_join_code,
)
from core.models import joining as core_models_joining
from core.tests.factories import (
    RegionAdminFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    VolunteerRequestFactory,
)

pytestmark = pytest.mark.django_db

JULY_1 = datetime.date(2026, 7, 1)
JULY_5 = datetime.date(2026, 7, 5)
STAMP = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.UTC)


def test_str_representations():
    user = UserFactory(email="alice@example.test")
    tournament = TournamentFactory(name="World Cup")
    membership = TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    assert str(tournament) == "World Cup"
    assert str(RegionAdminFactory(user=user, region="germany")) == "alice@example.test — Germany"
    assert str(membership) == "alice@example.test — World Cup (Host)"


def test_default_ordering_is_by_name():
    created = ["Zebra", "Alpha", "Middle"]
    for name in created:
        TournamentFactory(name=name)
    names = Tournament.objects.values_list("name", flat=True)
    assert [name for name in names if name in created] == ["Alpha", "Middle", "Zebra"]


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


@pytest.mark.parametrize(
    "overrides",
    [{"start_date": JULY_1, "end_date": JULY_1}],
)
def test_tournament_full_clean_accepts(overrides):
    TournamentFactory(**overrides).full_clean()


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


def _persist(tournament, how):
    if how == "full_clean":
        tournament.full_clean()
        return
    tournament.save(update_fields=["is_archived"] if how == "update_fields" else None)
    tournament.refresh_from_db()


@pytest.mark.parametrize("how", ["full_clean", "save", "update_fields"])
@pytest.mark.parametrize(
    "was_archived, archive, expected",
    [(False, True, "fresh"), (True, False, None), (True, True, STAMP)],
)
def test_archived_at_follows_is_archived(how, was_archived, archive, expected):
    tournament = TournamentFactory(
        is_archived=was_archived, archived_at=STAMP if was_archived else None
    )
    tournament.is_archived = archive
    _persist(tournament, how)
    if expected == "fresh":
        assert tournament.archived_at not in (None, STAMP)
    else:
        assert tournament.archived_at == expected


VIOLATIONS = {
    "tournament_slug_unique": lambda: TournamentFactory.create_batch(2, slug="dup"),
    "tournament_end_before_start": lambda: TournamentFactory(start_date=JULY_5, end_date=JULY_1),
    "archived_without_timestamp": lambda: Tournament.objects.filter(
        pk=TournamentFactory().pk
    ).update(is_archived=True, archived_at=None),
    "timestamp_without_archived": lambda: Tournament.objects.filter(
        pk=TournamentFactory().pk
    ).update(is_archived=False, archived_at=STAMP),
    "membership_role": lambda: TournamentMembershipFactory(role="superadmin"),
    "membership_unique": lambda: TournamentMembershipFactory.create_batch(
        2, user=UserFactory(), tournament=TournamentFactory()
    ),
    "region_admin_unique": lambda: RegionAdminFactory.create_batch(
        2, user=UserFactory(), region="germany"
    ),
}


@pytest.mark.parametrize("violation", VIOLATIONS)
def test_db_constraints(violation):
    with pytest.raises(IntegrityError):
        VIOLATIONS[violation]()


class TestJoinCode:
    def test_alphabet_has_no_lookalikes(self):
        assert not set("01OIL") & set(JOIN_CODE_ALPHABET)

    def test_a_link_draws_a_fresh_code_and_recreate_replaces_it(self):
        tournament = TournamentFactory()
        link = JoinLink.create_for(tournament, label="Helpers")
        first = link.code
        assert len(first) == 8
        assert set(first) <= set(JOIN_CODE_ALPHABET)
        assert (link.label, link.auto_approve, link.active, link.role_keys) == (
            "Helpers",
            False,
            True,
            [],
        )
        link.deactivate()
        link.refresh_from_db()
        assert link.revoked_at is not None and not link.active and link.code == first
        second = link.recreate()
        link.refresh_from_db()
        assert second != first and link.code == second
        assert link.active and link.revoked_at is None

    def test_a_tournament_may_have_several_links(self):
        tournament = TournamentFactory()
        one = JoinLink.create_for(tournament, label="Referees")
        two = JoinLink.create_for(tournament, label="Helpers Saturday")
        assert one.code != two.code
        assert list(tournament.join_links.all()) == [one, two]

    def test_create_retries_when_the_code_is_taken(self, monkeypatch):
        taken = JoinLink.create_for(TournamentFactory()).code
        draws = iter([taken, "ABCDEFGH"])
        monkeypatch.setattr(core_models_joining, "generate_join_code", lambda: next(draws))
        assert JoinLink.create_for(TournamentFactory()).code == "ABCDEFGH"

    def test_create_gives_up_after_repeated_clashes(self, monkeypatch):
        taken = JoinLink.create_for(TournamentFactory()).code
        monkeypatch.setattr(core_models_joining, "generate_join_code", lambda: taken)
        tournament = TournamentFactory()
        with pytest.raises(IntegrityError, match="unused join code"):
            JoinLink.create_for(tournament)
        assert not tournament.join_links.exists()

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
    def test_defaults_and_str(self):
        user = UserFactory(email="ada@example.test")
        tournament = TournamentFactory(name="World Cup")
        req = VolunteerRequestFactory(user=user, tournament=tournament, last_name="Lovelace")
        assert req.status == VolunteerRequest.Status.PENDING
        assert (req.decided_by, req.decided_at, req.note) == (None, None, "")
        assert req.full_name == "Ada Lovelace"
        assert str(req) == "ada@example.test at World Cup (Pending)"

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

    def test_pending_requests_are_per_tournament(self):
        user = UserFactory()
        VolunteerRequestFactory.create_batch(2, user=user)
        assert user.volunteer_requests.count() == 2

    def test_status_is_constrained(self):
        with pytest.raises(IntegrityError):
            VolunteerRequestFactory(status="maybe")

    def test_user_and_tournament_deletes_cascade(self):
        by_user, by_tournament = VolunteerRequestFactory(), VolunteerRequestFactory()
        decider = UserFactory()
        VolunteerRequest.objects.filter(pk=by_tournament.pk).update(decided_by=decider)
        by_user.user.delete()
        decider.delete()
        assert list(VolunteerRequest.objects.all()) == [by_tournament]
        by_tournament.tournament.delete()
        assert not VolunteerRequest.objects.exists()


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
