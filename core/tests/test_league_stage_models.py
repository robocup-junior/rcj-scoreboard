"""Tests for core.League and core.Stage models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import League, Stage
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory

# ---------------------------------------------------------------------------
# League — basic creation & Meta
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_created_via_factory():
    league = LeagueFactory()
    assert league.pk is not None
    assert league.tournament is not None
    assert league.name
    assert league.abbrev
    assert league.created_at is not None


def test_league_ordering_meta():
    assert League._meta.ordering == ["tournament", "order", "name"]


# ---------------------------------------------------------------------------
# League.abbrev — uppercase normalisation + regex validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_abbrev_uppercased_on_save():
    league = LeagueFactory(abbrev="ir")
    league.refresh_from_db()
    assert league.abbrev == "IR"


@pytest.mark.django_db
def test_league_abbrev_regex_rejects_non_alnum():
    league = LeagueFactory.build(abbrev="I-R")
    with pytest.raises(ValidationError):
        league.full_clean()


@pytest.mark.django_db
def test_league_abbrev_regex_rejects_lowercase_pre_save():
    # `full_clean` runs the validator BEFORE save()'s uppercase
    # normalisation, so a lowercase value fails validation even
    # though save() would have fixed it. Documents the ordering.
    league = LeagueFactory.build(abbrev="ir")
    with pytest.raises(ValidationError):
        league.full_clean()


# ---------------------------------------------------------------------------
# League — unique constraints (scoped to tournament)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_unique_tournament_abbrev():
    league = LeagueFactory(abbrev="IR")
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, abbrev="IR")


@pytest.mark.django_db
def test_league_unique_tournament_name():
    league = LeagueFactory(name="Infrared")
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, name="Infrared")


@pytest.mark.django_db
def test_league_unique_tournament_order():
    league = LeagueFactory(order=1)
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, order=1)


@pytest.mark.django_db
def test_league_same_abbrev_across_tournaments_allowed():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    LeagueFactory(tournament=t1, abbrev="IR")
    # Must not raise:
    LeagueFactory(tournament=t2, abbrev="IR")


@pytest.mark.django_db
def test_league_abbrev_unique_is_case_insensitive_at_db_level():
    """Raw SQL path bypasses save() normalisation; DB must still reject
    case-variant duplicates within a tournament (mirrors User.email)."""
    league = LeagueFactory(abbrev="IR")
    # Bypass save() by going through .update() on a sibling row.
    sibling = LeagueFactory(tournament=league.tournament, abbrev="OTHER")
    with pytest.raises(IntegrityError):
        League.objects.filter(pk=sibling.pk).update(abbrev="ir")


# ---------------------------------------------------------------------------
# League.__str__
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_str():
    tournament = TournamentFactory(name="Worlds 2026")
    league = LeagueFactory(tournament=tournament, name="Infrared")
    assert str(league) == "Infrared (Worlds 2026)"


# ---------------------------------------------------------------------------
# Stage — basic creation, status default, Meta
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_created_via_factory():
    stage = StageFactory()
    assert stage.pk is not None
    assert stage.league is not None
    assert stage.name
    assert stage.created_at is not None


@pytest.mark.django_db
def test_stage_status_defaults_to_draft():
    stage = StageFactory()
    assert stage.status == "draft"


def test_stage_status_textchoices_exposes_three_values():
    values = {s.value for s in Stage.Status}
    assert values == {"draft", "open", "complete"}


def test_stage_ordering_meta():
    assert Stage._meta.ordering == ["league", "order"]


@pytest.mark.django_db
def test_stage_queryset_returns_stages_ordered_by_league_then_order():
    # Interleaved orders across two leagues; result must group by league
    # (League pk ascending) then order within each league.
    league_a = LeagueFactory()
    league_b = LeagueFactory()
    s_a2 = StageFactory(league=league_a, order=2)
    s_b1 = StageFactory(league=league_b, order=1)
    s_a1 = StageFactory(league=league_a, order=1)
    s_b2 = StageFactory(league=league_b, order=2)

    ordered = list(Stage.objects.all())

    # The two leagues came from successive SubFactory calls, so
    # league_a.pk < league_b.pk; within each league, order ascends.
    assert ordered == [s_a1, s_a2, s_b1, s_b2]


# ---------------------------------------------------------------------------
# Stage — stage_type / league_app are free-form (acceptance criterion)
# ---------------------------------------------------------------------------


def test_stage_type_has_no_choices():
    assert not Stage._meta.get_field("stage_type").choices


def test_stage_league_app_has_no_choices():
    assert not Stage._meta.get_field("league_app").choices


@pytest.mark.django_db
def test_stage_accepts_arbitrary_league_app_and_type():
    # Would-be future rescue-app type; no DB error expected.
    stage = StageFactory(league_app="rescue", stage_type="heats")
    stage.refresh_from_db()
    assert stage.league_app == "rescue"
    assert stage.stage_type == "heats"


# ---------------------------------------------------------------------------
# Stage — constraints and index
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_unique_league_order():
    stage = StageFactory(order=1)
    with pytest.raises(IntegrityError):
        StageFactory(league=stage.league, order=1)


@pytest.mark.django_db
def test_stage_same_order_across_leagues_allowed():
    # Each call creates its own LeagueFactory via SubFactory, so the
    # unique(league, order) constraint does not trigger.
    s1 = StageFactory(order=1)
    s2 = StageFactory(order=1)
    assert s1.pk is not None
    assert s2.pk is not None
    assert s1.league_id != s2.league_id


@pytest.mark.django_db
def test_stage_status_check_constraint_rejects_invalid_value():
    stage = StageFactory()
    with pytest.raises(IntegrityError):
        # Bypass the Python TextChoices layer to prove the DB
        # CheckConstraint is the safety net underneath.
        Stage.objects.filter(pk=stage.pk).update(status="garbage")


def test_stage_app_type_index_exists():
    index_fields = {tuple(idx.fields) for idx in Stage._meta.indexes}
    assert ("league_app", "stage_type") in index_fields


# ---------------------------------------------------------------------------
# Cascades — Tournament → League → Stage
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_tournament_delete_cascades_to_league_and_stage():
    stage = StageFactory()
    tournament = stage.league.tournament
    league_pk, stage_pk = stage.league.pk, stage.pk
    tournament.delete()
    assert not League.objects.filter(pk=league_pk).exists()
    assert not Stage.objects.filter(pk=stage_pk).exists()


@pytest.mark.django_db
def test_league_delete_cascades_to_stage():
    stage = StageFactory()
    stage_pk = stage.pk
    stage.league.delete()
    assert not Stage.objects.filter(pk=stage_pk).exists()
