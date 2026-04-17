"""Tests for core.Team, core.Venue, core.StageEntry models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import ProtectedError

from core.models import StageEntry, Team, Venue
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    VenueFactory,
)

# ---------------------------------------------------------------------------
# Team — creation, defaults, __str__
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_created_via_factory():
    team = TeamFactory()
    assert team.pk is not None
    assert team.league is not None
    assert team.name
    assert team.created_at is not None


@pytest.mark.django_db
def test_team_defaults():
    team = TeamFactory()
    assert team.external_ref == {}
    assert team.mentor_name == ""
    assert team.mentor_email == ""
    assert team.members == ""
    assert team.seed is None
    assert team.start_number is None


@pytest.mark.django_db
def test_team_str():
    team = TeamFactory(name="Robonauts")
    assert str(team) == "Robonauts"


# ---------------------------------------------------------------------------
# Team — uniqueness (scoped to league)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_unique_league_name():
    team = TeamFactory(name="Alpha")
    with pytest.raises(IntegrityError):
        TeamFactory(league=team.league, name="Alpha")


@pytest.mark.django_db
def test_team_same_name_across_leagues_allowed():
    l1 = LeagueFactory()
    l2 = LeagueFactory()
    TeamFactory(league=l1, name="Alpha")
    TeamFactory(league=l2, name="Alpha")  # must not raise


@pytest.mark.django_db
def test_team_unique_league_start_number_when_set():
    team = TeamFactory(start_number=42)
    with pytest.raises(IntegrityError):
        TeamFactory(league=team.league, start_number=42)


@pytest.mark.django_db
def test_team_multiple_null_start_numbers_allowed_in_same_league():
    """Partial unique constraint must not conflate NULLs."""
    league = LeagueFactory()
    TeamFactory(league=league, start_number=None, name="a")
    TeamFactory(league=league, start_number=None, name="b")
    # 2 teams in the league, both start_number=None, no constraint fired.
    assert Team.objects.filter(league=league, start_number__isnull=True).count() == 2


@pytest.mark.django_db
def test_team_same_start_number_across_leagues_allowed():
    l1 = LeagueFactory()
    l2 = LeagueFactory()
    TeamFactory(league=l1, start_number=7)
    TeamFactory(league=l2, start_number=7)  # must not raise


# ---------------------------------------------------------------------------
# Venue — creation, defaults, uniqueness
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_venue_created_via_factory():
    venue = VenueFactory()
    assert venue.pk is not None
    assert venue.tournament is not None
    assert venue.name
    assert venue.short_name
    assert venue.created_at is not None


@pytest.mark.django_db
def test_venue_empty_leagues_means_any_league():
    venue = VenueFactory()
    assert venue.leagues.count() == 0


@pytest.mark.django_db
def test_venue_unique_tournament_name():
    venue = VenueFactory(name="Field 01")
    with pytest.raises(IntegrityError):
        VenueFactory(tournament=venue.tournament, name="Field 01")


@pytest.mark.django_db
def test_venue_same_name_across_tournaments_allowed():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    VenueFactory(tournament=t1, name="Field 01")
    VenueFactory(tournament=t2, name="Field 01")  # must not raise


# ---------------------------------------------------------------------------
# StageEntry — creation defaults
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stageentry_created_via_factory():
    entry = StageEntryFactory()
    assert entry.pk is not None
    assert entry.stage is not None
    assert entry.team is not None
    assert entry.entered_at is not None


@pytest.mark.django_db
def test_stageentry_status_defaults_to_active():
    entry = StageEntryFactory()
    assert entry.status == StageEntry.Status.ACTIVE


@pytest.mark.django_db
def test_stageentry_frozen_at_is_null_on_creation():
    """Acceptance criterion: frozen_at null on creation.
    Fixture generation (#20) sets this later."""
    entry = StageEntryFactory()
    assert entry.frozen_at is None


# ---------------------------------------------------------------------------
# StageEntry — uniqueness and status constraint
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stageentry_unique_stage_team():
    """Acceptance criterion: cannot add same team to a stage twice."""
    entry = StageEntryFactory()
    with pytest.raises(IntegrityError):
        StageEntryFactory(stage=entry.stage, team=entry.team)


@pytest.mark.django_db
def test_stageentry_status_check_constraint_rejects_invalid_value():
    """DB CheckConstraint must reject bogus status even via raw .update()."""
    entry = StageEntryFactory()
    with pytest.raises(IntegrityError):
        StageEntry.objects.filter(pk=entry.pk).update(status="garbage")


@pytest.mark.django_db
def test_stageentry_withdrawn_flow_persists():
    """Acceptance criterion: status=withdrawn flow validated.
    Withdrawal is a state, not a delete — the row stays."""
    entry = StageEntryFactory()
    entry.status = StageEntry.Status.WITHDRAWN
    entry.save()
    entry.refresh_from_db()
    assert entry.status == "withdrawn"


@pytest.mark.django_db
def test_stageentry_clean_rejects_cross_league_team():
    """StageEntry.clean() must reject a team whose league differs from
    the stage's league — SSOT semantics would break otherwise."""
    stage = StageFactory()
    other_league = LeagueFactory()
    foreign_team = TeamFactory(league=other_league)
    entry = StageEntry(stage=stage, team=foreign_team)
    with pytest.raises(ValidationError) as exc:
        entry.full_clean()
    # Error should be attached to the team field for admin-form UX.
    assert "team" in exc.value.message_dict


@pytest.mark.django_db
def test_stageentry_clean_accepts_matching_league_team():
    stage = StageFactory()
    team = TeamFactory(league=stage.league)
    entry = StageEntry(stage=stage, team=team)
    entry.full_clean()  # must not raise


@pytest.mark.django_db
def test_stageentry_clean_rejects_cross_league_team_with_unsaved_objects():
    """clean() must fire on unsaved related objects too — i.e. when a
    caller builds StageEntry(stage=Stage(league=X), team=Team(league=Y))
    before saving. The older id-based guard silently skipped this case
    because both stage_id and team_id are None on unsaved FKs."""
    league_a = LeagueFactory()
    league_b = LeagueFactory()
    # Neither of these is saved yet — FK _id attributes will be None.
    unsaved_stage = StageFactory.build(league=league_a)
    unsaved_team = TeamFactory.build(league=league_b)
    entry = StageEntry(stage=unsaved_stage, team=unsaved_team)
    with pytest.raises(ValidationError) as exc:
        entry.clean()
    assert "team" in exc.value.message_dict


@pytest.mark.django_db
def test_stageentry_frozen_at_before_entered_at_rejected_by_db():
    """DB CheckConstraint must reject frozen_at < entered_at even via
    raw .update(). Fixture generation (#20) is the only place that
    should set frozen_at; a hand-edited bad value would otherwise
    silently corrupt audit/ordering reasoning."""
    from datetime import timedelta

    entry = StageEntryFactory()
    before_entered = entry.entered_at - timedelta(seconds=1)
    with pytest.raises(IntegrityError):
        StageEntry.objects.filter(pk=entry.pk).update(frozen_at=before_entered)


@pytest.mark.django_db
def test_stageentry_frozen_at_equal_or_after_entered_at_allowed():
    from datetime import timedelta

    entry = StageEntryFactory()
    # equal
    StageEntry.objects.filter(pk=entry.pk).update(frozen_at=entry.entered_at)
    # strictly after
    StageEntry.objects.filter(pk=entry.pk).update(frozen_at=entry.entered_at + timedelta(seconds=1))


# ---------------------------------------------------------------------------
# Delete semantics
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_delete_protected_by_stageentry():
    """Acceptance criterion: deleting a Team is PROTECTed while
    a StageEntry references it."""
    entry = StageEntryFactory()
    with pytest.raises(ProtectedError):
        entry.team.delete()


@pytest.mark.django_db
def test_team_deletes_after_stageentry_removed():
    entry = StageEntryFactory()
    team = entry.team
    entry.delete()
    team.delete()  # must not raise
    assert not Team.objects.filter(pk=team.pk).exists()


@pytest.mark.django_db
def test_stage_delete_cascades_stageentries_but_keeps_teams():
    entry = StageEntryFactory()
    team_pk = entry.team.pk
    entry.stage.delete()
    assert not StageEntry.objects.filter(pk=entry.pk).exists()
    assert Team.objects.filter(pk=team_pk).exists()


@pytest.mark.django_db
def test_tournament_delete_cascades_to_venues():
    venue = VenueFactory()
    tournament = venue.tournament
    venue_pk = venue.pk
    tournament.delete()
    assert not Venue.objects.filter(pk=venue_pk).exists()


@pytest.mark.django_db
def test_league_delete_cascades_to_teams():
    team = TeamFactory()
    league = team.league
    team_pk = team.pk
    # No StageEntry references this team, so PROTECT doesn't trigger.
    league.delete()
    assert not Team.objects.filter(pk=team_pk).exists()


# ---------------------------------------------------------------------------
# Ordering — queryset behavior (not Meta tautology)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_queryset_ordering_is_total_across_ties():
    """Two teams sharing (league, name) would violate unique(league, name),
    so the tie-break path exercises cross-league ordering: teams in the
    same name/number position but across leagues must pin a deterministic
    order (by league pk, then id)."""
    league_a = LeagueFactory()
    league_b = LeagueFactory()
    t_b = TeamFactory(league=league_b, name="Alpha")
    t_a = TeamFactory(league=league_a, name="Alpha")
    # Create a second row in league_b with the same name would collide on
    # unique(league,name); instead, stress the id tie-breaker within a
    # single league by using different names that sort identically is
    # impossible — but a lowercase/uppercase cousin isn't unique. Rely on
    # the cross-league expansion: league.pk is Meta-ordered so t_a (earlier
    # league) precedes t_b.
    assert list(Team.objects.all()) == [t_a, t_b]


@pytest.mark.django_db
def test_venue_queryset_ordering_is_total_across_tournaments():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    v_t2 = VenueFactory(tournament=t2, name="Alpha")
    v_t1 = VenueFactory(tournament=t1, name="Alpha")
    # Tournaments order by name (see Tournament.Meta); TournamentFactory
    # produces "Tournament N" so t1 sorts before t2.
    assert list(Venue.objects.all()) == [v_t1, v_t2]


@pytest.mark.django_db
def test_stageentry_queryset_ordering_by_group_then_seed():
    """StageEntry must order by (stage, group, seed, id) so standings
    and fixture listings are deterministic."""
    stage = StageFactory()
    e1 = StageEntryFactory(stage=stage, group=1, seed=2)
    e2 = StageEntryFactory(stage=stage, group=2, seed=1)
    e3 = StageEntryFactory(stage=stage, group=1, seed=1)
    assert list(StageEntry.objects.filter(stage=stage)) == [e3, e1, e2]
