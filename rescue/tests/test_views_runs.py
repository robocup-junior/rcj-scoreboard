"""Rescue runs list on the Runs page: filters, bulk delete, run edit and denials."""

import pytest
from django.contrib.messages import get_messages

from core.mixins import role_denied_message
from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from rescue.models import RescueRun
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from rescue.tests.views_helpers import (
    _edit_version,
    _error_messages,
    _map_editor_url,
    _maps_url,
    _member,
    _rescue_league,
    _run_edit_data,
    _run_edit_url,
    _run_stage,
    _runs_url,
    _staff,
)
from tests.helpers import pick_rows

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Run overview: filters, bulk delete, edit
# ---------------------------------------------------------------------------


def test_run_overview_filters_by_round_field_team(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    round_a = RescueRoundFactory(stage=stage, name="R1")
    round_b = RescueRoundFactory(stage=stage, name="R2")
    team_a = TeamFactory(league=stage.league, name="Alpha")
    team_b = TeamFactory(league=stage.league, name="Beta")
    RescueRunFactory(stage=stage, round=round_a, team=team_a)
    RescueRunFactory(stage=stage, round=round_b, team=team_b)
    client.force_login(_staff(tournament, "rescue.committee"))

    def listed(**query):
        resp = client.get(_runs_url(tournament, stage.league, stage), query)
        return [run.team.name for run in resp.context["runs"]]

    assert listed(round=round_a.pk) == ["Alpha"]
    assert listed(team=team_b.pk) == ["Beta"]
    assert listed(judge="none") == ["Alpha", "Beta"]


def test_run_filters_offer_only_this_leagues_fields_and_teams_and_narrow_by_team(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    other = _run_stage(tournament, league=_rescue_league(tournament, abbrev="RM")).league
    mine = RescueFieldFactory(tournament=tournament, name="Line 1")
    theirs = RescueFieldFactory(tournament=tournament, name="Maze 1")
    theirs.leagues.set([other])
    alpha = TeamFactory(league=stage.league, name="Alpha")
    beta = TeamFactory(league=stage.league, name="Beta")
    TeamFactory(league=other, name="Gamma")
    RescueRunFactory(stage=stage, team=alpha, field=mine)
    RescueRunFactory(stage=stage, team=beta, field=mine)
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _runs_url(tournament, stage.league, stage)

    ctx = client.get(url).context
    assert [name for _, name in ctx["field_choices"]] == ["Line 1"]
    assert [name for _, name in ctx["team_choices"]] == ["Alpha", "Beta"]
    assert [r.team.name for r in client.get(url, {"team": alpha.pk}).context["runs"]] == ["Alpha"]
    both = client.get(url, {"team": [alpha.pk, beta.pk]}).context["runs"]
    assert sorted(r.team.name for r in both) == ["Alpha", "Beta"]


def test_run_filters_take_several_rounds_and_statuses(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    r1, r2, r3 = (RescueRoundFactory(stage=stage, name=f"R{i}") for i in (1, 2, 3))
    for rnd, status in ((r1, "pending"), (r2, "scored"), (r3, "pending")):
        RescueRunFactory(stage=stage, round=rnd, status=status)
    client.force_login(_staff(tournament, "rescue.committee"))
    url = _runs_url(tournament, stage.league, stage)

    def listed(**query):
        return sorted(r.round.name for r in client.get(url, query).context["runs"])

    assert listed(round=[r1.pk, r3.pk]) == ["R1", "R3"]
    assert listed(status=["scored", "pending"]) == ["R1", "R2", "R3"]
    assert listed(round=[r1.pk, r2.pk], status="pending") == ["R1"]
    assert listed(round=[r1.pk, 99999]) == ["R1"]  # a round of another stage drops out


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

    resp = client.post(
        _runs_url(tournament, stage.league, stage),
        {"action": "delete", "run_id": [run_a.pk, run_b.pk]},
    )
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
        {"action": "delete", "run_id": [run.pk for run in runs.values()]},
    )

    assert resp.status_code in (302, 303)
    remaining = set(RescueRun.objects.filter(stage=stage).values_list("status", flat=True))
    assert remaining == {
        RescueRun.Status.RUNNING,
        RescueRun.Status.SCORED,
        RescueRun.Status.SIGNED,
        RescueRun.Status.NO_SHOW,
    }
    texts = [str(m) for m in get_messages(resp.wsgi_request)]
    assert "Deleted 1 run(s)." in texts
    assert any(text.startswith("Skipped 4 played run(s)") for text in texts)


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
    save PENDING/0 over the judge's result."""
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    stale_version = _edit_version(client, tournament, stage, run)

    judged = RescueRun.objects.get(pk=run.pk)
    judged.status = RescueRun.Status.SCORED
    judged.score = 120
    judged.save()

    resp = client.post(
        _run_edit_url(tournament, stage.league, stage, run),
        _run_edit_data(run, stale_version, status=RescueRun.Status.PENDING, score=0),
    )

    assert resp.status_code == 409
    assert any("changed after you opened the form" in m for m in _error_messages(resp))
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 120)
    # The re-rendered form carries the current values and version, so a
    # deliberate second save goes through.
    assert resp.context["run_version"] == str(RescueRun.objects.get(pk=run.pk).version)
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


@pytest.mark.parametrize("page", ["maps", "map_editor", "runs"])
def test_rescue_write_denial_names_the_role(client, page):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    league = stage.league
    url = {
        "maps": lambda: _maps_url(tournament, league, stage),
        "map_editor": lambda: _map_editor_url(
            tournament, league, stage, RescueMapFactory(stage=stage)
        ),
        "runs": lambda: _runs_url(tournament, league, stage),
    }[page]()
    # Anonymous visitors are sent to login; a signed-in user without a role gets the
    # explained 403 naming the roles that may write here.
    client.force_login(UserFactory())
    resp = client.post(url, {})
    assert resp.status_code == 403
    assert (
        role_denied_message("Rescue: League organizer and organizers", tournament)
        in resp.content.decode()
    )


def test_add_rounds_refuses_a_count_and_a_length_past_their_maximum(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))
    for data in ({"count": 21, "slot_minutes": 12}, {"count": 3, "slot_minutes": 481}):
        resp = client.post(
            _runs_url(tournament, stage.league, stage), {"action": "add_rounds", **data}
        )
        assert resp.status_code == 400
    assert not stage.rescue_rounds.exists()


# ---------------------------------------------------------------------------
# Natural order: R2 before R10, Line 2 before Line 10
# ---------------------------------------------------------------------------


def test_the_runs_page_lists_rounds_and_fields_in_natural_order(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    for name in ("R10", "R2", "R1"):
        RescueRoundFactory(stage=stage, name=name)
    for name in ("Line 10", "Line 2", "Line 1"):
        RescueFieldFactory(tournament=tournament, name=name)
    client.force_login(_staff(tournament, "rescue.committee"))

    ctx = client.get(_runs_url(tournament, stage.league, stage)).context

    assert [r.name for r in ctx["rounds"]] == ["R1", "R2", "R10"]  # the Rounds card
    assert [name for _, name in ctx["round_choices"]] == ["R1", "R2", "R10"]
    assert [name for _, name in ctx["field_choices"]] == ["Line 1", "Line 2", "Line 10"]


def test_the_run_edit_form_offers_rounds_in_natural_order(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    r10, r2, r1 = (RescueRoundFactory(stage=stage, name=n) for n in ("R10", "R2", "R1"))
    run = RescueRunFactory(stage=stage)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    page = client.get(_run_edit_url(tournament, stage.league, stage, run)).content.decode()

    rows = pick_rows(page, "round")
    assert rows[0][:2] == ("", "No round")
    assert [value for value, _, _ in rows[1:]] == [str(r.pk) for r in (r1, r2, r10)]
