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
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with a Line stage, a host and a committee member."""
    tournament = TournamentFactory(is_public=False)
    return (
        tournament,
        _run_stage(tournament),
        _member(tournament, TournamentMembership.Role.HOST),
        _staff(tournament, "rescue.committee"),
    )


world = module_world(build_world)


def _stage(world):
    """A stage of its own in the world's league, so a test starts with no runs and no rounds."""
    tournament, stage, *_ = world
    return _run_stage(tournament, league=stage.league)


# ---------------------------------------------------------------------------
# Run overview: filters, bulk delete, edit
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_the_run_filters_take_rounds_statuses_teams_and_offer_only_this_leagues_choices(
    client, world, monkeypatch
):
    tournament, _stage0, _host, committee = world
    stage = _stage(world)
    other = _run_stage(tournament, league=_rescue_league(tournament, abbrev="RM")).league
    mine = RescueFieldFactory(tournament=tournament, name="Line 1")
    theirs = RescueFieldFactory(tournament=tournament, name="Maze 1")
    theirs.leagues.set([other])
    alpha = TeamFactory(league=stage.league, name="Alpha")
    beta = TeamFactory(league=stage.league, name="Beta")
    TeamFactory(league=other, name="Gamma")
    r1, r2, r3 = (RescueRoundFactory(stage=stage, name=f"R{i}") for i in (1, 2, 3))
    for rnd, team, status in ((r1, alpha, "pending"), (r2, beta, "scored"), (r3, alpha, "pending")):
        RescueRunFactory(stage=stage, round=rnd, team=team, field=mine, status=status)
    client.force_login(committee)
    url = _runs_url(tournament, stage.league, stage)

    def listed(**query):
        return sorted(
            f"{r.round.name} {r.team.name}" for r in client.get(url, query).context["runs"]
        )

    monkeypatch.setattr("rescue.views.schedule.PAGE_SIZE", 2)  # the list is paged (before any
    resp = client.get(url)  # filter is saved: a plain visit would apply it)
    assert resp.context["page"].paginator.num_pages == 2
    assert len(resp.context["runs"]) == 2
    monkeypatch.undo()
    ctx = client.get(url).context
    assert [name for _, name in ctx["field_choices"]] == ["Line 1"]
    assert [name for _, name in ctx["team_choices"]] == ["Alpha", "Beta"]
    assert listed(round=r1.pk) == ["R1 Alpha"]
    assert listed(team=beta.pk) == ["R2 Beta"]
    assert listed(team=[alpha.pk, beta.pk]) == ["R1 Alpha", "R2 Beta", "R3 Alpha"]
    assert listed(judge="none") == ["R1 Alpha", "R2 Beta", "R3 Alpha"]
    assert listed(round=[r1.pk, r3.pk]) == ["R1 Alpha", "R3 Alpha"]
    assert listed(status=["scored", "pending"]) == ["R1 Alpha", "R2 Beta", "R3 Alpha"]
    assert listed(round=[r1.pk, r2.pk], status="pending") == ["R1 Alpha"]
    assert listed(round=[r1.pk, 99999]) == ["R1 Alpha"]  # a round of another stage drops out


def test_the_bulk_delete_removes_unplayed_runs_and_reports_the_played_ones_it_skipped(
    client, world
):
    tournament, _stage0, host, committee = world
    stage = _stage(world)
    url = _runs_url(tournament, stage.league, stage)
    client.force_login(host)
    runs = [RescueRunFactory(stage=stage) for _ in range(2)]
    resp = client.post(url, {"action": "delete", "run_id": [run.pk for run in runs]})
    assert resp.status_code in (302, 303)
    assert RescueRun.objects.filter(stage=stage).count() == 0

    for user in (committee, host):
        runs = {status: RescueRunFactory(stage=stage, status=status) for status in RescueRun.Status}
        client.force_login(user)
        resp = client.post(url, {"action": "delete", "run_id": [run.pk for run in runs.values()]})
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
        RescueRun.objects.filter(stage=stage).delete()


@pytest.mark.sweep
def test_the_run_edit_page_saves_refuses_a_stale_form_and_lets_each_role_do_its_part(client, world):
    tournament, _stage0, host, committee = world
    stage = _stage(world)
    url_of = lambda run: _run_edit_url(tournament, stage.league, stage, run)  # noqa: E731
    client.force_login(host)
    run = RescueRunFactory(stage=stage, adjustment=0, status=RescueRun.Status.PENDING)
    version = _edit_version(client, tournament, stage, run)
    scored = _run_edit_data(
        run, version, status=RescueRun.Status.SCORED, score=42, time_seconds=90, adjustment=-5
    )
    assert client.post(url_of(run), scored).status_code in (302, 303)
    run.refresh_from_db()
    assert (run.status, run.score, run.adjustment) == (RescueRun.Status.SCORED, 42, -5)

    # A host who opened the form before a judge scored the run must not save PENDING/0 over it.
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.PENDING)
    stale_version = _edit_version(client, tournament, stage, run)
    judged = RescueRun.objects.get(pk=run.pk)
    judged.status = RescueRun.Status.SCORED
    judged.score = 120
    judged.save()
    resp = client.post(
        url_of(run),
        _run_edit_data(run, stale_version, status=RescueRun.Status.PENDING, score=0),
    )
    assert resp.status_code == 409
    assert resp.context["form"].stale
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 120)
    # Keep the draft and the original token. Retrying cannot overwrite the judge.
    assert resp.context["run_version"] == stale_version
    assert str(resp.context["form"]["score"].value()) == "0"
    assert b"data-stale-reload" in resp.content

    data = _run_edit_data(run, "", score=0)  # a post without a version is refused too
    del data["version"]
    assert client.post(url_of(run), data).status_code == 409
    run.refresh_from_db()
    assert run.score == 120

    # the host changes a signed run
    signed = RescueRunFactory(stage=stage, status=RescueRun.Status.SIGNED, score=80)
    version = _edit_version(client, tournament, stage, signed)
    resp = client.post(url_of(signed), _run_edit_data(signed, version, score=85))
    assert resp.status_code in (302, 303)
    signed.refresh_from_db()
    assert (signed.status, signed.score) == (RescueRun.Status.SIGNED, 85)

    # the committee signs off a scored run
    client.force_login(committee)
    version = _edit_version(client, tournament, stage, run)
    resp = client.post(
        url_of(run), _run_edit_data(run, version, status=RescueRun.Status.SIGNED, score=120)
    )
    assert resp.status_code in (302, 303)
    run.refresh_from_db()
    assert run.status == RescueRun.Status.SIGNED


@pytest.mark.sweep
def test_rescue_write_denial_names_the_role(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    league = stage.league
    # Anonymous visitors are sent to login; a signed-in user without a role gets the
    # explained 403 naming the roles that may write here.
    client.force_login(UserFactory())
    for url in (
        _maps_url(tournament, league, stage),
        _map_editor_url(tournament, league, stage, RescueMapFactory(stage=stage)),
        _runs_url(tournament, league, stage),
    ):
        resp = client.post(url, {})
        assert resp.status_code == 403, url
        assert (
            role_denied_message("Rescue committee and organizers", tournament)
            in resp.content.decode()
        )


@pytest.mark.sweep
def test_rounds_are_added_within_their_limits_and_listed_in_natural_order(client, world):
    """R2 before R10, Line 2 before Line 10: on the Runs page and in the run edit form."""
    tournament, _stage0, host, committee = world
    stage = _stage(world)
    client.force_login(committee)
    for data in ({"count": 21, "slot_minutes": 12}, {"count": 3, "slot_minutes": 481}):
        resp = client.post(
            _runs_url(tournament, stage.league, stage), {"action": "add_rounds", **data}
        )
        assert resp.status_code == 400
    assert not stage.rescue_rounds.exists()

    r10, r2, r1 = (RescueRoundFactory(stage=stage, name=n) for n in ("R10", "R2", "R1"))
    for name in ("Line 10", "Line 2", "Line 1"):
        RescueFieldFactory(tournament=tournament, name=name)
    ctx = client.get(_runs_url(tournament, stage.league, stage)).context
    assert [r.name for r in ctx["rounds"]] == ["R1", "R2", "R10"]  # the Rounds card
    assert [name for _, name in ctx["round_choices"]] == ["R1", "R2", "R10"]
    assert [name for _, name in ctx["field_choices"]] == ["Line 1", "Line 2", "Line 10"]

    run = RescueRunFactory(stage=stage)
    client.force_login(host)
    page = client.get(_run_edit_url(tournament, stage.league, stage, run)).content.decode()
    rows = pick_rows(page, "round")
    assert rows[0][:2] == ("", "No round")
    assert [value for value, _, _ in rows[1:]] == [str(r.pk) for r in (r1, r2, r10)]
