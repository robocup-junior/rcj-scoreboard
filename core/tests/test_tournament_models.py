"""Verify core.Tournament and core.TournamentMembership models."""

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
def test_tournament_is_public_defaults_to_false():
    t = TournamentFactory()
    assert t.is_public is False


@pytest.mark.django_db
def test_tournament_is_archived_defaults_to_false():
    t = TournamentFactory()
    assert t.is_archived is False


@pytest.mark.django_db
def test_tournament_archived_at_defaults_to_none():
    t = TournamentFactory()
    assert t.archived_at is None


@pytest.mark.django_db
def test_tournament_has_third_place_match_defaults_to_true():
    t = TournamentFactory()
    assert t.has_third_place_match is True


@pytest.mark.django_db
def test_tournament_scoring_defaults():
    t = TournamentFactory()
    assert t.points_win == 3
    assert t.points_draw == 1
    assert t.points_loss == 0


@pytest.mark.django_db
def test_tournament_description_defaults_to_empty():
    t = TournamentFactory()
    assert t.description == ""


@pytest.mark.django_db
def test_tournament_external_ref_defaults_to_empty_dict():
    t = TournamentFactory()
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


# ---------------------------------------------------------------------------
# Tournament — uniqueness constraints
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_tournament_slug_uniqueness_enforced():
    TournamentFactory(slug="world-cup")
    with pytest.raises(IntegrityError):
        TournamentFactory(slug="world-cup")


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
def test_deleting_region_succeeds_when_no_tournaments():
    region = RegionFactory()
    pk = region.pk
    region.delete()
    assert not Tournament.objects.filter(region_id=pk).exists()


# ---------------------------------------------------------------------------
# TournamentMembership — creation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_membership_created_with_user_tournament_and_role():
    tm = TournamentMembershipFactory()
    assert tm.pk is not None
    assert tm.user is not None
    assert tm.tournament is not None
    assert tm.role == "host"
    assert tm.created_at is not None


@pytest.mark.django_db
def test_membership_str_includes_user_tournament_and_role():
    user = UserFactory(email="alice@example.test")
    tournament = TournamentFactory(name="World Cup")
    tm = TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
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
def test_membership_accepts_host_role():
    tm = TournamentMembershipFactory(role="host")
    tm.full_clean()
    assert tm.role == "host"


@pytest.mark.django_db
def test_membership_accepts_editor_role():
    tm = TournamentMembershipFactory(role="editor")
    tm.full_clean()
    assert tm.role == "editor"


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
