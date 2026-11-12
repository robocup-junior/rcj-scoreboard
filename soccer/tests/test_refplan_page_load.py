"""The referee plan page (R17): a GET is a plain page view, never a solve or a solver import."""

import builtins
import datetime
import zoneinfo
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.tests.factories import TeamFactory
from soccer.models import RefereePlanDraft
from soccer.refplan import quick_solver_status, solve
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    SoccerStageConfigFactory,
)

pytestmark = pytest.mark.django_db


def _fill(tournament, league, stage, *, teams, matches, referees):
    """A day of ``matches`` between ``teams`` teams, ``referees`` available referees."""
    if not hasattr(stage, "soccer_config"):
        SoccerStageConfigFactory(stage=stage)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
    team_rows = [TeamFactory(league=league) for _ in range(teams)]
    for i in range(matches):
        MatchFactory(
            stage=stage,
            home_team=team_rows[i % teams],
            away_team=team_rows[(i + 7) % teams],
            scheduled_start=day + datetime.timedelta(minutes=10 * i),
            duration=datetime.timedelta(minutes=8),
        )
    for _ in range(referees):
        ref = RefereeFactory(tournament=tournament, experience_level=Decimal("3.0"))
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref, starts_at=day, ends_at=day + datetime.timedelta(hours=10)
        )
    for _ in range(RefereePlanDraft.KEEP):
        RefereePlanDraft.objects.create(
            tournament=tournament,
            input_fingerprint="x",
            result={"matches": {str(i): {"why": "y" * 300} for i in range(matches)}},
        )


def _get(client, tournament):
    url = reverse("soccer:referee_plan", kwargs={"slug": tournament.slug})
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url)
    assert response.status_code == 200
    return response, len(queries)


def test_get_does_not_solve_or_import_the_solver(
    host_client, tournament, league, stage, monkeypatch
):
    _fill(tournament, league, stage, teams=50, matches=150, referees=30)
    real_import = builtins.__import__

    def no_solver_import(name, *args, **kwargs):
        assert not name.startswith("ortools"), "the plan page imported OR-Tools on GET"
        return real_import(name, *args, **kwargs)

    def no_solve(*args, **kwargs):
        raise AssertionError("the plan page ran the solver on GET")

    monkeypatch.setattr(builtins, "__import__", no_solver_import)
    monkeypatch.setattr(solve, "run_plan", no_solve)
    monkeypatch.setattr("soccer.views.refplan.run_plan", no_solve)

    response, _ = _get(host_client, tournament)
    assert "Recent plans" in response.content.decode()


def test_query_count_does_not_grow_with_the_tournament(host_client, tournament, league, stage):
    _fill(tournament, league, stage, teams=50, matches=150, referees=30)
    response, count = _get(host_client, tournament)

    # The shell counts the Drafts (P-N12b) and the events waiting to be published (P-C19).
    assert count <= 27
    # The page lists drafts without loading their (large) proposals.
    assert len(response.context["drafts"]) == RefereePlanDraft.KEEP
    assert all("result" in d.get_deferred_fields() for d in response.context["drafts"])


def test_query_count_is_the_same_for_a_tiny_and_a_big_tournament(
    host_client, tournament, league, stage
):
    _fill(tournament, league, stage, teams=4, matches=2, referees=1)
    _, small = _get(host_client, tournament)
    _fill(tournament, league, stage, teams=50, matches=150, referees=30)
    _, big = _get(host_client, tournament)

    assert big == small


def test_quick_status_reports_the_installed_solver_without_importing_it(monkeypatch):
    real_import = builtins.__import__

    def no_solver_import(name, *args, **kwargs):
        assert not name.startswith("ortools")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_solver_import)
    status = quick_solver_status()
    assert status.available and status.version


def test_quick_status_respects_the_switch(settings):
    settings.REFEREE_SOLVER_ENABLED = False
    status = quick_solver_status()
    assert not status.available and "switched off" in status.reason


def test_a_broken_install_still_refuses_the_run_with_the_reason(
    host_client, tournament, league, stage, monkeypatch
):
    _fill(tournament, league, stage, teams=4, matches=2, referees=1)
    real_import = builtins.__import__

    def failing(name, *args, **kwargs):
        if name.startswith("ortools"):
            raise ImportError("libortools.so: wrong ELF class")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing)
    url = reverse("soccer:referee_plan", kwargs={"slug": tournament.slug})
    response = host_client.post(url, {"scope": "stage", "stage": stage.pk, "mode": "fill"})
    assert response.status_code == 503
    assert "wrong ELF class" in response.content.decode()
