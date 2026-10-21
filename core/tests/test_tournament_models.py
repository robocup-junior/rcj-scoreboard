"""Region, RegionAdmin, Tournament and TournamentMembership models."""

import datetime
import importlib

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import ProtectedError

from core.models import Region, RegionAdmin, Tournament, TournamentMembership
from core.tests.factories import (
    RegionAdminFactory,
    RegionFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

JULY_1 = datetime.date(2026, 7, 1)
JULY_5 = datetime.date(2026, 7, 5)
STAMP = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.UTC)


def test_str_representations():
    user = UserFactory(email="alice@example.test")
    region = RegionFactory(name="Europe")
    tournament = TournamentFactory(name="World Cup", region=region)
    membership = TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    assert str(region) == "Europe"
    assert str(tournament) == "World Cup"
    assert str(RegionAdminFactory(user=user, region=region)) == "alice@example.test — Europe"
    assert str(membership) == "alice@example.test — World Cup (Host)"


def test_tournament_defaults():
    tournament = TournamentFactory()
    tournament.refresh_from_db()
    assert tournament.is_public is tournament.is_archived is False
    assert tournament.archived_at is None
    assert tournament.has_third_place_match is True
    assert (tournament.points_win, tournament.points_draw, tournament.points_loss) == (3, 1, 0)
    assert tournament.description == ""
    assert tournament.external_ref == {}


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


@pytest.mark.parametrize("role", ["host", "editor", "invalid_role"])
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
