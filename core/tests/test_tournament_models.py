"""Region, RegionAdmin, Tournament and TournamentMembership models."""

import datetime
import importlib

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import ProtectedError

from core import models as core_models
from core.models import (
    JOIN_CODE_ALPHABET,
    Region,
    RegionAdmin,
    Tournament,
    TournamentMembership,
    VolunteerRequest,
    normalize_join_code,
)
from core.tests.factories import (
    RegionAdminFactory,
    RegionFactory,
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
    region = RegionFactory(name="Europe")
    tournament = TournamentFactory(name="World Cup", region=region)
    membership = TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    assert str(region) == "Europe"
    assert str(tournament) == "World Cup"
    assert str(RegionAdminFactory(user=user, region=region)) == "alice@example.test — Europe"
    assert str(membership) == "alice@example.test — World Cup (Editor)"


def test_tournament_defaults():
    tournament = TournamentFactory()
    tournament.refresh_from_db()
    assert tournament.is_public is tournament.is_archived is False
    assert tournament.archived_at is None
    assert tournament.has_third_place_match is True
    assert (tournament.points_win, tournament.points_draw, tournament.points_loss) == (3, 1, 0)
    assert tournament.description == ""
    assert tournament.external_ref == {}
    assert tournament.join_code is None
    assert tournament.show_join_link_to_members is True


@pytest.mark.parametrize(
    "factory, model", [(TournamentFactory, Tournament), (RegionFactory, Region)]
)
def test_default_ordering_is_by_name(factory, model):
    created = ["Zebra", "Alpha", "Middle"]
    for name in created:
        factory(name=name)
    names = model.objects.values_list("name", flat=True)
    assert [name for name in names if name in created] == ["Alpha", "Middle", "Zebra"]


def test_region_country_codes_round_trip_and_validate():
    region = RegionFactory(country_codes=["DE", "AT"])
    region.refresh_from_db()
    assert sorted(str(code) for code in region.country_codes) == ["AT", "DE"]
    assert list(RegionFactory().country_codes) == []
    with pytest.raises(ValidationError) as exc:
        RegionFactory.build(country_codes=["XX"]).full_clean()
    assert "country_codes" in exc.value.message_dict


def test_seed_default_region_is_idempotent_and_guarded():
    migration = importlib.import_module("core.migrations.0016_seed_default_region")
    Region.objects.all().delete()
    migration.seed_default_region(apps, None)
    assert Region.objects.filter(slug="global").exists()
    migration.seed_default_region(apps, None)
    assert list(Region.objects.values_list("slug", flat=True)) == ["global"]


@pytest.mark.parametrize(
    "field, overrides",
    [
        ("end_date", {"start_date": JULY_5, "end_date": JULY_1}),
        ("timezone", {"timezone": "Fake/Timezone"}),
        ("timezone", {"timezone": ""}),
        ("timezone", {"timezone": "../etc/passwd"}),
        ("slug", {"slug": "NOT VALID!!!"}),
    ],
)
def test_tournament_full_clean_rejects(field, overrides):
    tournament = TournamentFactory.build(region=RegionFactory(), **overrides)
    with pytest.raises(ValidationError) as exc:
        tournament.full_clean()
    assert field in exc.value.message_dict


@pytest.mark.parametrize(
    "overrides",
    [
        {"start_date": JULY_1, "end_date": JULY_1},
        {"timezone": "America/New_York"},
        {"is_archived": True, "archived_at": STAMP},
    ],
)
def test_tournament_full_clean_accepts(overrides):
    TournamentFactory(**overrides).full_clean()


@pytest.mark.parametrize("role", ["host", "editor", "referee", "invalid_role"])
def test_membership_role_validation(role):
    membership = TournamentMembershipFactory.build(
        user=UserFactory(), tournament=TournamentFactory(), role=role
    )
    if role == "invalid_role":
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
    "region_name_unique": lambda: RegionFactory.create_batch(2, name="Europe"),
    "region_slug_unique": lambda: RegionFactory.create_batch(2, slug="europe"),
    "region_admin_unique": lambda: RegionAdminFactory.create_batch(
        2, user=UserFactory(), region=RegionFactory()
    ),
}


@pytest.mark.parametrize("violation", VIOLATIONS)
def test_db_constraints(violation):
    with pytest.raises(IntegrityError):
        VIOLATIONS[violation]()


def test_membership_and_region_admin_uniqueness_is_per_pair():
    user, region, tournament = UserFactory(), RegionFactory(), TournamentFactory()
    TournamentMembershipFactory.create_batch(2, user=user)
    TournamentMembershipFactory.create_batch(2, tournament=tournament)
    RegionAdminFactory.create_batch(2, user=user)
    RegionAdminFactory.create_batch(2, region=region)


def test_region_is_protected_while_referenced():
    for dependant in (TournamentFactory(), RegionAdminFactory()):
        with pytest.raises(ProtectedError):
            dependant.region.delete()


def test_user_and_tournament_deletes_cascade_to_roles():
    membership = TournamentMembershipFactory()
    region_role = RegionAdminFactory(user=membership.user)
    membership.user.delete()
    assert not TournamentMembership.objects.filter(pk=membership.pk).exists()
    assert not RegionAdmin.objects.filter(pk=region_role.pk).exists()

    membership = TournamentMembershipFactory()
    membership.tournament.delete()
    assert not TournamentMembership.objects.filter(pk=membership.pk).exists()


class TestJoinCode:
    def test_alphabet_has_no_lookalikes(self):
        assert not set("01OIL") & set(JOIN_CODE_ALPHABET)

    def test_rotate_draws_a_fresh_code_and_disable_clears_it(self):
        tournament = TournamentFactory()
        first = tournament.rotate_join_code()
        assert len(first) == 8
        assert set(first) <= set(JOIN_CODE_ALPHABET)
        tournament.refresh_from_db()
        assert tournament.join_code == first
        second = tournament.rotate_join_code()
        assert second != first
        tournament.disable_join()
        tournament.refresh_from_db()
        assert tournament.join_code is None

    def test_rotate_retries_when_the_code_is_taken(self, monkeypatch):
        TournamentFactory().rotate_join_code()
        taken = Tournament.objects.get(join_code__isnull=False).join_code
        draws = iter([taken, "ABCDEFGH"])
        monkeypatch.setattr(core_models, "generate_join_code", lambda: next(draws))
        tournament = TournamentFactory()
        assert tournament.rotate_join_code() == "ABCDEFGH"

    def test_rotate_gives_up_after_repeated_clashes(self, monkeypatch):
        other = TournamentFactory()
        other.rotate_join_code()
        monkeypatch.setattr(core_models, "generate_join_code", lambda: other.join_code)
        tournament = TournamentFactory()
        with pytest.raises(IntegrityError, match="unused join code"):
            tournament.rotate_join_code()
        tournament.refresh_from_db()
        assert tournament.join_code is None

    def test_many_tournaments_may_have_joining_off(self):
        TournamentFactory()
        TournamentFactory()
        assert Tournament.objects.filter(join_code__isnull=True).count() >= 2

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


class TestEnsureReferee:
    def test_creates_a_referee_membership(self):
        user, tournament = UserFactory(), TournamentFactory()
        membership = TournamentMembership.ensure_referee(user, tournament)
        assert membership.role == TournamentMembership.Role.REFEREE
        assert TournamentMembership.ensure_referee(user, tournament) == membership
        assert TournamentMembership.objects.filter(user=user).count() == 1

    @pytest.mark.parametrize("role", ["host", "editor"])
    def test_keeps_an_existing_role(self, role):
        existing = TournamentMembershipFactory(role=role)
        membership = TournamentMembership.ensure_referee(existing.user, existing.tournament)
        assert membership.pk == existing.pk
        assert membership.role == role


def test_backfill_gives_linked_referees_a_membership():
    from soccer.tests.factories import RefereeFactory

    migration = importlib.import_module("core.migrations.0028_referee_join_code")
    tournament = TournamentFactory()
    linked = RefereeFactory(tournament=tournament, user=UserFactory())
    host = TournamentMembershipFactory(tournament=tournament, role="host")
    RefereeFactory(tournament=tournament, user=host.user)
    RefereeFactory(tournament=tournament)  # unlinked: nothing to backfill
    migration.backfill_referee_memberships(apps, None)
    migration.backfill_referee_memberships(apps, None)
    roles = dict(tournament.memberships.values_list("user_id", "role"))
    assert roles == {linked.user_id: "referee", host.user_id: "host"}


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
