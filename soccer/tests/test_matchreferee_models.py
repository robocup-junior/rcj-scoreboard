"""``MatchReferee``: validation branches and the bye guard."""

import datetime

import pytest
from django.core.exceptions import ValidationError

from soccer.models import Match, MatchReferee
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from soccer.tests.scheduling_helpers import MIN25, eligible_referee, scheduled_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return scheduled_match(stage)


@pytest.fixture
def ref(match):
    return eligible_referee(match.stage.league)


def _minutes(n):
    return datetime.timedelta(minutes=n)


def _naive_start(match, ref):
    match.scheduled_start = match.scheduled_start.replace(tzinfo=None)


def _bye(match, ref):
    match.is_bye = True


def _other_tournament(match, ref):
    # In memory only: saving a referee into another tournament is refused by core.audit.
    ref.tournament = RefereeFactory().tournament


def _template_duration_outlasts_window(match, ref):
    template = match.stage.league.tournament.schedule_template
    template.default_match_duration = _minutes(30)
    template.save()
    match.duration = None
    with unlogged_writes("test data: a short availability window"):
        ref.availability.update(
            starts_at=match.scheduled_start, ends_at=match.scheduled_start + MIN25
        )


def _home_conflict(match, ref):
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)


@pytest.mark.parametrize(
    "breakage, field, message",
    [
        (_naive_start, "match", "timezone-aware"),
        (_bye, "match", "bye match"),
        (_other_tournament, "referee", "same tournament"),
        (_template_duration_outlasts_window, "referee", "availability window covering"),
        (_home_conflict, "referee", "has a conflict of interest with the home team ("),
    ],
)
def test_clean_rejects(match, ref, breakage, field, message):
    breakage(match, ref)
    with pytest.raises(ValidationError) as exc:
        MatchReferee(match=match, referee=ref).full_clean()
    assert message in str(exc.value.error_dict[field][0])


def test_match_cannot_flip_to_bye_while_referees_assigned():
    match = MatchRefereeFactory().match
    tournament = match.stage.league.tournament
    match.is_bye = True
    match.status = Match.Status.COMPLETED
    match.away_team = None
    match.home_goals, match.away_goals = 10, 0
    match.home_points, match.away_points = tournament.points_win, 0
    with pytest.raises(ValidationError) as exc:
        match.save()
    assert "assignments exist" in str(exc.value.error_dict["is_bye"][0])
