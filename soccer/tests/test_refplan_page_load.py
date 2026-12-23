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
from soccer.tests.factories import (
    MatchFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    SoccerStageConfigFactory,
)
from tests.facets import facet, patched

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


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
        PersonAvailabilityFactory(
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


def _break_ortools(monkeypatch):
    """A broken OR-Tools install: the package is there, importing it fails."""
    real_import = builtins.__import__

    def failing(name, *args, **kwargs):
        if name.startswith("ortools"):
            raise ImportError("libortools.so: wrong ELF class")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing)


def facet_the_page_loads_without_the_solver_and_its_queries_do_not_grow(
    host_client, tournament, league, stage, monkeypatch
):
    """Loading the page neither imports OR-Tools nor solves, and costs few queries however big
    the tournament is. One 150-match world serves both checks (building it takes seconds)."""
    _fill(tournament, league, stage, teams=12, matches=40, referees=10)
    response, count = _get(host_client, tournament)
    # The shell counts the Drafts (P-N12b) and the events waiting to be published (P-C19).
    assert (
        count <= 33
    )  # + the running-tournaments banner, the Stage pick list, the sidebar's application link
    # and enquiry count, the clash notices' one read of the scheduled matches, and the one read
    # of the caller's tournament links that the visibility check, the menu and the banner share
    # The page lists drafts without loading their (large) proposals.
    assert len(response.context["drafts"]) == RefereePlanDraft.KEEP
    assert all("result" in d.get_deferred_fields() for d in response.context["drafts"])

    _break_ortools(monkeypatch)  # a broken install shows only on a run, never on a view
    response, _ = _get(host_client, tournament)
    html = response.content.decode()
    assert "Recent plans" in html and "The planner proposes referees" in html
    assert "wrong ELF class" not in html


def facet_a_broken_install_still_refuses_the_run_with_the_reason(
    host_client, tournament, league, stage, monkeypatch
):
    _fill(tournament, league, stage, teams=4, matches=2, referees=1)
    _break_ortools(monkeypatch)
    url = reverse("soccer:referee_plan", kwargs={"slug": tournament.slug})
    response = host_client.post(url, {"scope": "stage", "stage": stage.pk, "mode": "fill"})
    assert response.status_code == 503
    assert "wrong ELF class" in response.content.decode()


@pytest.mark.django_db
def test_scenarios(request, league, stage, tournament):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with (
        facet(request, league, stage, tournament) as get,
        patched() as p,
    ):  # the_page_loads_without_the_solver_and_its_queries_do_not_grow
        facet_the_page_loads_without_the_solver_and_its_queries_do_not_grow(
            host_client=get("host_client"),
            tournament=tournament,
            league=league,
            stage=stage,
            monkeypatch=p.monkeypatch,
        )
    with (
        facet(request, league, stage, tournament) as get,
        patched() as p,
    ):  # a_broken_install_still_refuses_the_run_with_the_reason
        facet_a_broken_install_still_refuses_the_run_with_the_reason(
            host_client=get("host_client"),
            tournament=tournament,
            league=league,
            stage=stage,
            monkeypatch=p.monkeypatch,
        )
