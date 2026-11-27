"""Rescue run overview: filters, bulk delete, run edit and denials."""

from datetime import UTC, datetime

import pytest
from django.contrib.messages import get_messages

from core.mixins import role_denied_message
from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from rescue.models import RescueRun
from rescue.tests.factories import RescueMapFactory, RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _edit_version,
    _error_messages,
    _map_editor_url,
    _maps_url,
    _member,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _runs_url,
    _schedule_url,
    _staff,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Run overview: filters, bulk delete, edit
# ---------------------------------------------------------------------------


def test_run_overview_filters_by_round_field_team(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    round_a = RescueRoundFactory(tournament=tournament, name="R1")
    round_b = RescueRoundFactory(tournament=tournament, name="R2")
    team_a = TeamFactory(league=stage.league, name="Alpha")
    team_b = TeamFactory(league=stage.league, name="Beta")
    RescueRunFactory(stage=stage, round=round_a, team=team_a)
    RescueRunFactory(stage=stage, round=round_b, team=team_b)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_runs_url(tournament, stage.league, stage), {"round": "R1"})
    html = resp.content.decode()
    assert "Alpha" in html
    assert "Beta" not in html

    resp = client.get(_runs_url(tournament, stage.league, stage), {"team": "Bet"})
    html = resp.content.decode()
    assert "Beta" in html
    assert "Alpha" not in html


def test_run_overview_paginates(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    for _ in range(55):
        RescueRunFactory(stage=stage)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_runs_url(tournament, stage.league, stage))
    assert resp.context["page"].paginator.num_pages == 2
    assert len(resp.context["runs"]) == 50


def test_run_overview_bulk_delete(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run_a = RescueRunFactory(stage=stage)
    run_b = RescueRunFactory(stage=stage)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_runs_url(tournament, stage.league, stage), {"run_id": [run_a.pk, run_b.pk]})
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 0


@pytest.mark.parametrize("role", ["rescue.committee", TournamentMembership.Role.HOST])
def test_run_overview_bulk_delete_skips_played_runs_and_reports_them(client, role):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    runs = {status: RescueRunFactory(stage=stage, status=status) for status in RescueRun.Status}
    user = _staff(tournament, role) if role == "rescue.committee" else _member(tournament, role)
    client.force_login(user)

    resp = client.post(
        _runs_url(tournament, stage.league, stage),
        {"run_id": [run.pk for run in runs.values()]},
    )

    assert resp.status_code in (302, 303)
    remaining = set(RescueRun.objects.filter(stage=stage).values_list("status", flat=True))
    assert remaining == {
        RescueRun.Status.RUNNING,
        RescueRun.Status.SCORED,
        RescueRun.Status.SIGNED,
    }
    texts = [str(m) for m in get_messages(resp.wsgi_request)]
    assert "Deleted 3 run(s)." in texts
    assert any(text.startswith("Skipped 3 played run(s)") for text in texts)


def test_run_overview_offers_delete_checkbox_only_for_unplayed_runs(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    pending = RescueRunFactory(stage=stage, status=RescueRun.Status.PENDING)
    cancelled = RescueRunFactory(stage=stage, status=RescueRun.Status.CANCELLED)
    scored = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED)
    signed = RescueRunFactory(stage=stage, status=RescueRun.Status.SIGNED)
    client.force_login(_staff(tournament, "rescue.committee"))

    html = client.get(_runs_url(tournament, stage.league, stage)).content.decode()

    assert f'name="run_id" value="{pending.pk}"' in html
    assert f'name="run_id" value="{cancelled.pk}"' in html
    assert f'name="run_id" value="{scored.pk}"' not in html
    assert f'name="run_id" value="{signed.pk}"' not in html


def test_run_edit_updates_fields(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, adjustment=0, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    version = _edit_version(client, tournament, stage, run)

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(
            run,
            version,
            status=RescueRun.Status.SCORED,
            score=42,
            time_seconds=90,
            adjustment=-5,
        ),
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SCORED
    assert run.score == 42
    assert run.adjustment == -5


def test_run_edit_rejects_form_opened_before_the_run_was_scored(client):
    """A host who opened the form before a judge scored the run must not
    save READY/0 over the judge's result."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.READY)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    stale_version = _edit_version(client, tournament, stage, run)

    judged = RescueRun.objects.get(pk=run.pk)
    judged.status = RescueRun.Status.SCORED
    judged.score = 120
    judged.save()

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, stale_version, status=RescueRun.Status.READY, score=0),
    )

    assert resp.status_code == 409
    assert any("changed after you opened the form" in m for m in _error_messages(resp))
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 120)
    # The re-rendered form carries the current values and version, so a
    # deliberate second save goes through.
    assert resp.context["run_version"] == RescueRun.objects.get(pk=run.pk).updated_at.isoformat()
    assert resp.context["form"]["score"].value() == 120


def test_run_edit_rejects_post_without_version(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=50)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    data = _run_edit_data(run, "", score=0)
    del data["version"]

    resp = client.post(_run_edit_url(tournament, stage.league, stage, run), data)

    assert resp.status_code == 409
    run.refresh_from_db()
    assert run.score == 50


def test_run_edit_committee_can_sign_off_a_scored_run(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=80)
    client.force_login(_staff(tournament, "rescue.committee"))
    version = _edit_version(client, tournament, stage, run)

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, version, status=RescueRun.Status.SIGNED),
    )

    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SIGNED


def test_run_edit_host_can_change_signed_run(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SIGNED, score=80)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    version = _edit_version(client, tournament, stage, run)

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, version, score=85),
    )

    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SIGNED, 85)


def test_run_start_time_is_entered_and_shown_in_tournament_timezone(client):
    tournament = TournamentFactory(is_public=False, timezone="Asia/Tokyo")
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    url = _run_edit_url(tournament, stage.league, stage, run)

    resp = client.post(
        url,
        _run_edit_data(
            run, _edit_version(client, tournament, stage, run), start_time="2026-07-17T09:00"
        ),
    )

    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.start_time == datetime(2026, 7, 17, 0, 0, tzinfo=UTC)  # 09:00 JST
    edit_html = client.get(url).content.decode()
    assert 'value="2026-07-17T09:00"' in edit_html
    assert "Asia/Tokyo" in edit_html
    overview_html = client.get(_runs_url(tournament, stage.league, stage)).content.decode()
    assert "2026-07-17 09:00" in overview_html
    assert "Asia/Tokyo" in overview_html


def test_public_anonymous_cannot_view_or_delete_runs(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage)

    resp = client.get(_runs_url(tournament, stage.league, stage))
    assert resp.status_code == 302

    resp = client.post(_runs_url(tournament, stage.league, stage), {"run_id": [run.pk]})
    assert resp.status_code == 302
    assert RescueRun.objects.filter(pk=run.pk).exists()


@pytest.mark.parametrize("page", ["maps", "map_editor", "schedule", "runs"])
def test_rescue_write_denial_names_the_role(client, page):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    league = stage.league
    url = {
        "maps": lambda: _maps_url(tournament, league, stage),
        "map_editor": lambda: _map_editor_url(
            tournament, league, stage, RescueMapFactory(stage=stage)
        ),
        "schedule": lambda: _schedule_url(tournament, league, stage),
        "runs": lambda: _runs_url(tournament, league, stage),
    }[page]()
    # Anonymous visitors are sent to login; a signed-in user without a role gets the
    # explained 403 naming the roles that may write here.
    client.force_login(UserFactory())
    resp = client.post(url, {})
    assert resp.status_code == 403
    assert (
        role_denied_message("Rescue committee and organizers", tournament) in resp.content.decode()
    )
