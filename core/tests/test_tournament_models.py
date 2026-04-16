"""Verify core.Tournament and core.TournamentMembership models."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import ProtectedError

from core.models import Tournament, TournamentMembership
from core.tests.factories import (
    RegionFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

# ---------------------------------------------------------------------------
# Tournament — field behavior & defaults
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_tournament_created_with_required_fields():
    t = TournamentFactory()
    assert t.pk is not None
    assert t.name
    assert t.slug
    assert t.region is not None
    assert t.created_at is not None
    assert t.updated_at is not None


@pytest.mark.django_db
def test_tournament_defaults():
    """All opt-in/scoring/archive defaults match the spec in one place."""
    t = TournamentFactory()
    assert t.is_public is False
    assert t.is_archived is False
    assert t.archived_at is None
    assert t.has_third_place_match is True
    assert t.points_win == 3
    assert t.points_draw == 1
    assert t.points_loss == 0
    assert t.description == ""
    t.refresh_from_db()
    assert t.external_ref == {}


@pytest.mark.django_db
def test_tournament_str_returns_name():
    t = TournamentFactory(name="World Cup 2026")
    assert str(t) == "World Cup 2026"


@pytest.mark.django_db
def test_tournament_default_ordering_is_by_name():
    TournamentFactory(name="Zebra Cup")
    TournamentFactory(name="Alpha League")
    TournamentFactory(name="Middle Open")
    names = list(Tournament.objects.values_list("name", flat=True))
    assert names == ["Alpha League", "Middle Open", "Zebra Cup"]


# ---------------------------------------------------------------------------
# Tournament — validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_tournament_rejects_blank_name_on_full_clean():
    t = TournamentFactory.build(name="", region=RegionFactory())
    with pytest.raises(ValidationError) as exc_info:
        t.full_clean()
    assert "name" in exc_info.value.message_dict


@pytest.mark.django_db
def test_tournament_rejects_blank_slug_on_full_clean():
    t = TournamentFactory.build(slug="", region=RegionFactory())
    with pytest.raises(ValidationError) as exc_info:
        t.full_clean()
    assert "slug" in exc_info.value.message_dict


@pytest.mark.django_db
def test_tournament_rejects_invalid_slug_on_full_clean():
    t = TournamentFactory.build(slug="NOT VALID!!!", region=RegionFactory())
    with pytest.raises(ValidationError) as exc_info:
        t.full_clean()
    assert "slug" in exc_info.value.message_dict


@pytest.mark.django_db
def test_tournament_rejects_end_date_before_start_date():
    t = TournamentFactory.build(
        region=RegionFactory(),
        start_date=datetime.date(2026, 7, 5),
        end_date=datetime.date(2026, 7, 1),
    )
    with pytest.raises(ValidationError) as exc_info:
        t.full_clean()
    assert "end_date" in exc_info.value.message_dict


@pytest.mark.django_db
def test_tournament_accepts_same_day_start_and_end():
    t = TournamentFactory(
        start_date=datetime.date(2026, 7, 1),
        end_date=datetime.date(2026, 7, 1),
    )
    t.full_clean()


@pytest.mark.django_db
def test_tournament_rejects_invalid_timezone():
    t = TournamentFactory.build(region=RegionFactory(), timezone="Fake/Timezone")
    with pytest.raises(ValidationError) as exc_info:
        t.full_clean()
    assert "timezone" in exc_info.value.message_dict


@pytest.mark.django_db
def test_tournament_rejects_empty_timezone():
    t = TournamentFactory.build(region=RegionFactory(), timezone="")
    with pytest.raises(ValidationError) as exc_info:
        t.full_clean()
    assert "timezone" in exc_info.value.message_dict


@pytest.mark.django_db
def test_tournament_rejects_path_traversal_timezone():
    t = TournamentFactory.build(region=RegionFactory(), timezone="../etc/passwd")
    with pytest.raises(ValidationError) as exc_info:
        t.full_clean()
    assert "timezone" in exc_info.value.message_dict


@pytest.mark.django_db
def test_tournament_accepts_valid_timezone():
    t = TournamentFactory(timezone="America/New_York")
    t.full_clean()


@pytest.mark.django_db
def test_tournament_accepts_consistent_archived_state():
    """An already-consistent archived state passes full_clean() without changes."""
    from django.utils import timezone as tz

    t = TournamentFactory(is_archived=True, archived_at=tz.now())
    t.full_clean()


# ---------------------------------------------------------------------------
# Tournament — uniqueness constraints
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_tournament_slug_uniqueness_enforced():
    TournamentFactory(slug="world-cup")
    with pytest.raises(IntegrityError):
        TournamentFactory(slug="world-cup")


# ---------------------------------------------------------------------------
# Tournament — DB-level check constraints
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_db_rejects_end_date_before_start_date():
    """CheckConstraint enforces date ordering even bypassing clean()."""
    with pytest.raises(IntegrityError):
        TournamentFactory(
            start_date=datetime.date(2026, 7, 5),
            end_date=datetime.date(2026, 7, 1),
        )


@pytest.mark.django_db(transaction=True)
def test_db_rejects_archived_without_timestamp():
    """CheckConstraint enforces archived state consistency.

    save() auto-syncs archived_at, so we bypass it with update() to
    verify the DB constraint is still the hard safety net.
    """
    t = TournamentFactory()
    with pytest.raises(IntegrityError):
        Tournament.objects.filter(pk=t.pk).update(is_archived=True, archived_at=None)


@pytest.mark.django_db(transaction=True)
def test_db_rejects_timestamp_without_archived():
    """CheckConstraint enforces the inverse: timestamp set but not archived.

    save() auto-syncs, so we bypass it with update() to verify the constraint.
    """
    from django.utils import timezone as tz

    t = TournamentFactory()
    with pytest.raises(IntegrityError):
        Tournament.objects.filter(pk=t.pk).update(is_archived=False, archived_at=tz.now())


@pytest.mark.django_db(transaction=True)
def test_db_rejects_invalid_role():
    """CheckConstraint enforces valid role values at DB level."""
    with pytest.raises(IntegrityError):
        TournamentMembershipFactory(role="superadmin")


# ---------------------------------------------------------------------------
# Tournament — FK behavior
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_deleting_region_blocked_while_tournaments_exist():
    """Region FK uses PROTECT — cannot delete a region that has tournaments."""
    t = TournamentFactory()
    with pytest.raises(ProtectedError):
        t.region.delete()


@pytest.mark.django_db
def test_clean_auto_populates_archived_at():
    """clean() auto-sets archived_at when is_archived toggled on."""
    t = TournamentFactory(is_archived=False)
    t.is_archived = True
    t.full_clean()
    assert t.archived_at is not None


@pytest.mark.django_db
def test_clean_clears_archived_at():
    """clean() auto-clears archived_at when is_archived toggled off."""
    from django.utils import timezone as tz

    t = TournamentFactory(is_archived=True, archived_at=tz.now())
    t.is_archived = False
    t.full_clean()
    assert t.archived_at is None


@pytest.mark.django_db
def test_clean_preserves_existing_archived_at():
    """clean() does not re-stamp archived_at when already set."""
    from django.utils import timezone as tz

    original_ts = tz.now()
    t = TournamentFactory(is_archived=True, archived_at=original_ts)
    t.full_clean()
    assert t.archived_at == original_ts


@pytest.mark.django_db
def test_save_auto_populates_archived_at_without_clean():
    """Direct save() (bypassing full_clean) still auto-syncs archived_at."""
    t = TournamentFactory()
    t.is_archived = True
    t.save()
    t.refresh_from_db()
    assert t.archived_at is not None


@pytest.mark.django_db
def test_save_clears_archived_at_without_clean():
    """Direct save() clears archived_at when is_archived toggled off."""
    from django.utils import timezone as tz

    t = TournamentFactory(is_archived=True, archived_at=tz.now())
    t.is_archived = False
    t.save()
    t.refresh_from_db()
    assert t.archived_at is None


@pytest.mark.django_db
def test_save_with_update_fields_includes_archived_at():
    """save(update_fields=["is_archived"]) must also persist archived_at,
    otherwise the DB CheckConstraint fires on the partial write."""
    t = TournamentFactory()
    t.is_archived = True
    t.save(update_fields=["is_archived"])
    t.refresh_from_db()
    assert t.is_archived is True
    assert t.archived_at is not None


# ---------------------------------------------------------------------------
# TournamentMembership — creation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_membership_created_with_user_tournament_and_role():
    tm = TournamentMembershipFactory()
    assert tm.pk is not None
    assert tm.user is not None
    assert tm.tournament is not None
    assert tm.role == TournamentMembership.Role.HOST
    assert tm.created_at is not None


@pytest.mark.django_db
def test_membership_str_includes_user_tournament_and_role():
    user = UserFactory(email="alice@example.test")
    tournament = TournamentFactory(name="World Cup")
    tm = TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    result = str(tm)
    assert "alice@example.test" in result
    assert "World Cup" in result
    assert "Editor" in result


# ---------------------------------------------------------------------------
# TournamentMembership — role validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_membership_rejects_invalid_role_on_full_clean():
    tm = TournamentMembershipFactory.build(
        user=UserFactory(),
        tournament=TournamentFactory(),
        role="invalid_role",
    )
    with pytest.raises(ValidationError) as exc_info:
        tm.full_clean()
    assert "role" in exc_info.value.message_dict


@pytest.mark.django_db
@pytest.mark.parametrize("role", [TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR])
def test_membership_accepts_valid_roles(role):
    tm = TournamentMembershipFactory(role=role)
    tm.full_clean()
    assert tm.role == role


# ---------------------------------------------------------------------------
# TournamentMembership — uniqueness constraint
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_cannot_add_same_user_twice_to_same_tournament():
    user = UserFactory()
    tournament = TournamentFactory()
    TournamentMembershipFactory(user=user, tournament=tournament)
    with pytest.raises(IntegrityError):
        TournamentMembershipFactory(user=user, tournament=tournament)


@pytest.mark.django_db
def test_same_user_can_join_different_tournaments():
    user = UserFactory()
    tm1 = TournamentMembershipFactory(user=user)
    tm2 = TournamentMembershipFactory(user=user)
    assert tm1.tournament != tm2.tournament


@pytest.mark.django_db
def test_same_tournament_can_have_different_members():
    tournament = TournamentFactory()
    tm1 = TournamentMembershipFactory(tournament=tournament)
    tm2 = TournamentMembershipFactory(tournament=tournament)
    assert tm1.user != tm2.user


# ---------------------------------------------------------------------------
# TournamentMembership — FK behavior
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_deleting_user_cascades_to_membership():
    tm = TournamentMembershipFactory()
    user = tm.user
    user.delete()
    assert not TournamentMembership.objects.filter(pk=tm.pk).exists()


@pytest.mark.django_db
def test_deleting_tournament_cascades_to_membership():
    tm = TournamentMembershipFactory()
    tournament = tm.tournament
    tournament.delete()
    assert not TournamentMembership.objects.filter(pk=tm.pk).exists()
