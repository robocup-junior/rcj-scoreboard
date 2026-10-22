"""RegionAdmin, Tournament and TournamentMembership models."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import RegionAdmin, Tournament, TournamentMembership
from core.tests.factories import (
    RegionAdminFactory,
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
    tournament = TournamentFactory(name="World Cup")
    membership = TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    assert str(tournament) == "World Cup"
    assert str(RegionAdminFactory(user=user, region="germany")) == "alice@example.test — Germany"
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


def test_default_ordering_is_by_name():
    created = ["Zebra", "Alpha", "Middle"]
    for name in created:
        TournamentFactory(name=name)
    names = Tournament.objects.values_list("name", flat=True)
    assert [name for name in names if name in created] == ["Alpha", "Middle", "Zebra"]


@pytest.mark.parametrize(
    "field, overrides",
    [
        ("end_date", {"start_date": JULY_5, "end_date": JULY_1}),
        ("timezone", {"timezone": "Fake/Timezone"}),
        ("timezone", {"timezone": ""}),
        ("timezone", {"timezone": "../etc/passwd"}),
        ("slug", {"slug": "NOT VALID!!!"}),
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
    "region_admin_unique": lambda: RegionAdminFactory.create_batch(
        2, user=UserFactory(), region="germany"
    ),
}


@pytest.mark.parametrize("violation", VIOLATIONS)
def test_db_constraints(violation):
    with pytest.raises(IntegrityError):
        VIOLATIONS[violation]()


def test_membership_and_region_admin_uniqueness_is_per_pair():
    user, tournament = UserFactory(), TournamentFactory()
    TournamentMembershipFactory.create_batch(2, user=user)
    TournamentMembershipFactory.create_batch(2, tournament=tournament)
    RegionAdminFactory.create_batch(2, user=user)
    RegionAdminFactory.create_batch(2, region="germany")


def test_user_and_tournament_deletes_cascade_to_roles():
    membership = TournamentMembershipFactory()
    region_role = RegionAdminFactory(user=membership.user)
    membership.user.delete()
    assert not TournamentMembership.objects.filter(pk=membership.pk).exists()
    assert not RegionAdmin.objects.filter(pk=region_role.pk).exists()

    membership = TournamentMembershipFactory()
    membership.tournament.delete()
    assert not TournamentMembership.objects.filter(pk=membership.pk).exists()
