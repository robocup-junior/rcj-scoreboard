"""Stages, matches and URLs shared by the auto-place view tests."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import FieldFactory, StageEntryFactory, StageFactory, TeamFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match, SoccerStageConfig
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)
from tests.audit_guard import unlogged_writes


def _frozen_at():
    # ``entered_at`` is auto_now_add; a future freeze keeps the gte-entered CHECK deterministic.
    return datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5)


def _unplaced_match(stage, sequence, home=None, away=None, duration=None):
    return MatchFactory(
        stage=stage,
        sequence=sequence,
        home_team=home,
        away_team=away,
        scheduled_start=None,
        field=None,
        duration=duration or datetime.timedelta(minutes=25),
    )


def _no_fit_match(stage, sequence):
    """A match longer than any field window: it can never be placed."""
    return _unplaced_match(stage, sequence, duration=datetime.timedelta(hours=5))


@pytest.fixture
def draft_stage(league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    return stage


@pytest.fixture
def frozen_stage(draft_stage, league):
    """Frozen entries and one unplaced match, but no fields or referees."""
    teams = [TeamFactory(league=league) for _ in range(2)]
    for team in teams:
        StageEntryFactory(stage=draft_stage, team=team, frozen_at=_frozen_at())
    _unplaced_match(draft_stage, 1, *teams)
    return draft_stage


@pytest.fixture
def ready_stage(frozen_stage, tournament, league):
    """``frozen_stage`` plus a 09:00-12:00 field window and one available referee."""
    field = FieldFactory(tournament=tournament, name="Field 1")
    FieldAvailabilityFactory(
        field=field,
        date=tournament.start_date,
        starts_at=datetime.time(9, 0),
        ends_at=datetime.time(12, 0),
    )
    ref = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    day_start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9, 0), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=day_start - datetime.timedelta(hours=1),
        ends_at=day_start + datetime.timedelta(hours=5),
    )
    return frozen_stage


def _url(stage, name="tournament:stage_autoplace_confirm"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _delete_matches(stage):
    Match.objects.filter(stage=stage).delete()


def _drop_fields(stage):
    stage.league.tournament.fields.all().delete()


def _progress_url(stage):
    return _url(stage, "soccer:stage_progress")


def _place_all(stage):
    """Give every match a time, as a finished auto-place run would."""
    field = stage.league.tournament.fields.get()
    kickoff = datetime.datetime.combine(
        stage.league.tournament.start_date,
        datetime.time(9, 0),
        tzinfo=zoneinfo.ZoneInfo(stage.league.tournament.timezone),
    )
    with unlogged_writes("test data: every match already has a time"):
        Match.objects.filter(stage=stage).update(scheduled_start=kickoff, field=field)
