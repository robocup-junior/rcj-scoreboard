import datetime

import pytest

from core.tests.factories import TeamFactory
from soccer.inspection import team_inspection_status
from soccer.models import Inspection
from soccer.tests.factories import InspectionFactory, RobotFactory

pytestmark = pytest.mark.django_db


def test_flag_helper_used_for_match_date():
    """A match's two teams resolve to inspection statuses for the match day."""
    day = datetime.date(2026, 6, 10)
    home = TeamFactory()
    away = TeamFactory()
    r_home = RobotFactory(team=home, number=1)
    InspectionFactory(robot=r_home, inspection_date=day, result=Inspection.Result.PASS)
    # away has a robot but no inspection -> missing
    RobotFactory(team=away, number=1)

    assert team_inspection_status(home, day) == "ok"
    assert team_inspection_status(away, day) == "missing"


import zoneinfo  # noqa: E402

from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402

from core.tests.factories import TournamentMembershipFactory, UserFactory  # noqa: E402
from soccer.tests.factories import (  # noqa: E402
    LeagueInspectionProfileFactory,
    MatchFactory,
)


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _schedule_on(match, day):
    tz = zoneinfo.ZoneInfo(match.stage.league.tournament.timezone)
    match.scheduled_start = timezone.make_aware(
        datetime.datetime.combine(day, datetime.time(9, 0)), tz
    )
    match.save(update_fields=["scheduled_start"])


def test_results_entry_marks_uninspected_team(client):
    day = datetime.date(2026, 6, 10)
    match = MatchFactory()
    # Make the match's league inspectable so the soft warning applies.
    LeagueInspectionProfileFactory(league=match.stage.league)
    # Home team has a robot but no inspection for the match day -> "missing".
    RobotFactory(team=match.home_team, number=1)
    _schedule_on(match, day)

    tournament = match.stage.league.tournament
    client.force_login(_editor(tournament))
    url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    resp = client.get(url + "?date=2026-06-10")
    assert resp.status_code == 200
    assert b"inspection-missing" in resp.content


def test_results_entry_no_marker_when_league_not_inspectable(client):
    """A match whose league has no inspection profile shows no marker."""
    day = datetime.date(2026, 6, 10)
    match = MatchFactory()
    # No LeagueInspectionProfile -> league is not inspectable.
    RobotFactory(team=match.home_team, number=1)
    _schedule_on(match, day)

    tournament = match.stage.league.tournament
    client.force_login(_editor(tournament))
    url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    resp = client.get(url + "?date=2026-06-10")
    assert resp.status_code == 200
    assert b"inspection-missing" not in resp.content
