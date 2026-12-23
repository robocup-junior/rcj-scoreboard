from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StageEntry
from core.tests.auto_seed_views_helpers import _ranked_source, _source, _target
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.services.advance import advance_state
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _tied_source(league):
    """Alpha, Bravo, Charlie beat each other in a cycle: tied on every sporting key."""
    return _source(
        league, ["Alpha", "Bravo", "Charlie"], [(0, 1, 1, 0), (1, 2, 1, 0), (2, 0, 1, 0)]
    )


def _url(stage, name="tournament:entry_populate_from_source"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _seeded(target):
    return list(target.entries.order_by("seed").values_list("team__name", flat=True))


def _flashes(resp):
    return [str(m) for m in resp.context["messages"]]


def _no_seed_source(league):
    target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league)
    SoccerStageConfigFactory(stage=target, se_bracket_size=4)
    return target


def test_a_later_stage_reviews_populates_and_rejects_what_the_service_rejects(host_client, league):
    source, _teams = _ranked_source(league, 6)
    target = _target(league, source)
    StageEntryFactory(stage=target, team=TeamFactory(league=league, name="Stray"), seed=1)
    resp = host_client.get(_url(target))
    body = resp.content.decode()
    assert resp.status_code == 200
    assert "Added (4)" in body and "Removed (1)" in body and "Stray" in body
    assert list(target.entries.values_list("team__name", flat=True)) == ["Stray"], "GET writes"

    resp = host_client.post(_url(target), follow=True)
    assert resp.redirect_chain[-1][0] == _url(target, "tournament:entry_list")
    assert _seeded(target) == ["T1", "T2", "T3", "T4"]
    assert f"Populated 4 seeded entries from {source.name}." in _flashes(resp)

    MatchFactory(stage=target)
    [flash] = _flashes(host_client.post(_url(target), follow=True))
    assert "reset fixtures before re-seeding" in flash
    assert _seeded(target) == ["T1", "T2", "T3", "T4"]
    orphan = _no_seed_source(LeagueFactory(tournament=league.tournament))
    [flash] = _flashes(host_client.post(_url(orphan), follow=True))
    assert "Nothing to reset" in flash
    assert not orphan.entries.exists()

    # A frozen target is not advanceable.
    other = LeagueFactory(tournament=league.tournament)
    frozen = _target(other, _ranked_source(other, 4)[0])
    StageEntryFactory(stage=frozen, frozen_at=timezone.now() + timedelta(days=1))
    state = advance_state(frozen)
    assert not state.is_eligible and state.reason == "target_frozen"


def test_a_short_supply_seeds_the_teams_there_are(host_client, league):
    """Under-supply never blocks: two teams for a bracket of four seed those two."""
    target = _target(league, _ranked_source(league, 2)[0])
    host_client.post(_url(target), follow=True)
    assert target.entries.count() == 2


def test_the_first_stage_resets_to_the_league_teams_and_rescue_does_too(host_client, league):
    first = StageFactory(league=league, order=1)
    quit_entry = StageEntryFactory(
        stage=first,
        team=TeamFactory(league=league, name="Quit"),
        status=StageEntry.Status.WITHDRAWN,
    )
    kept = StageEntryFactory(
        stage=first, team=TeamFactory(league=league, name="Kept"), group=2, seed=5
    )
    TeamFactory(league=league, name="Missing")
    body = host_client.get(_url(first)).content.decode()
    assert "Added (1)" in body and "Missing" in body
    assert "Re-activated (1)" in body and "Quit" in body
    host_client.post(_url(first))
    quit_entry.refresh_from_db()
    assert quit_entry.status == StageEntry.Status.ACTIVE
    assert set(first.entries.values_list("team__name", flat=True)) == {"Quit", "Missing", "Kept"}
    kept.refresh_from_db()
    assert (kept.group, kept.seed) == (2, 5), "a reset keeps groups and seeds"

    MatchFactory(stage=first)
    resp = host_client.get(_url(first), follow=True)
    assert any("no longer be reset" in m for m in _flashes(resp))

    rescue = LeagueFactory(tournament=league.tournament, league_type="rescue", abbrev="RSC")
    StageFactory(league=rescue, name="Main", order=1)
    challenge = StageFactory(league=rescue, name="Technical Challenge", order=2)
    TeamFactory(league=rescue, name="Robo")
    resp = host_client.get(_url(challenge))
    assert resp.status_code == 200
    assert "Robo" in resp.content.decode() and "team list" in resp.content.decode()
    host_client.post(_url(challenge))
    assert list(challenge.entries.values_list("team__name", flat=True)) == ["Robo"]


def _six_teams(league, *, tie, withdraw_leader=False):
    """A > B > C > D > E > F, except that ``tie`` (two indexes) drew 0-0."""
    results = [(i, j, 0 if (i, j) == tie else 1, 0) for i in range(6) for j in range(i + 1, 6)]
    source, teams = _source(league, list("ABCDEF"), results)
    if withdraw_leader:
        leader = source.entries.get(team=teams[0])
        leader.status = StageEntry.Status.WITHDRAWN
        leader.save()
    return source, teams


@pytest.fixture
def tied(league):
    source, teams = _tied_source(league)
    return source, teams, _target(league, source, size=2)


def test_a_tie_at_the_cut_is_reviewed_and_a_stale_or_forged_token_is_not_followed(
    host_client, league, tied
):
    source, teams, target = tied
    StageEntryFactory(stage=target, team=TeamFactory(league=league, name="Stray"), group=1)
    stray = ["Stray"]
    resp = host_client.get(_url(target))
    body = resp.content.decode()
    assert resp.status_code == 200
    assert resp.context["confirmed_cut_token"]
    assert "Confirm and populate" in body
    assert "Added (2)" in body and "Removed (1)" in body and "Stray" in body
    assert "Groups set on the current entries are cleared." in body
    assert body.index("Added (2)") < body.index("Confirm and populate")

    # The first post renders the same review without writing: qualification follows the
    # target's own places (a bracket of 2 here).
    resp = host_client.post(_url(target))
    body = resp.content.decode()
    assert resp.status_code == 200
    for text in ("Alpha", "Bravo", "Charlie", "Confirm and populate", "Removed (1)"):
        assert text in body
    assert (body.count("target-yes"), body.count("target-no")) == (2, 1)
    token = resp.context["confirmed_cut_token"]
    for data in ({}, {"confirmed_cut_token": "not-a-signed-token"}):
        assert host_client.post(_url(target), data).status_code == 200
    assert list(target.entries.values_list("team__name", flat=True)) == stray

    # Same tied set, but a new leader changes who qualifies: the old token is stale.
    delta = TeamFactory(league=league, name="Delta", start_number=0)
    StageEntryFactory(stage=source, team=delta)
    for opponent in teams:
        MatchFactory(
            stage=source,
            home_team=delta,
            away_team=opponent,
            status=Match.Status.COMPLETED,
            home_goals=3,
            away_goals=0,
            reported_by=UserFactory(),
            reported_at=timezone.now(),
        )
    assert host_client.post(_url(target), {"confirmed_cut_token": token}).status_code == 200
    assert list(target.entries.values_list("team__name", flat=True)) == stray
    token = host_client.post(_url(target)).context["confirmed_cut_token"]
    assert host_client.post(_url(target), {"confirmed_cut_token": token}).status_code == 302
    assert _seeded(target) == ["Delta", "Alpha"], "the tied seat goes in start number order"


def test_a_confirmed_tie_commits_and_one_resolved_before_the_confirm_needs_no_token(
    host_client, tied
):
    source, (alpha, _bravo, charlie), target = tied
    token = host_client.post(_url(target)).context["confirmed_cut_token"]
    resp = host_client.post(_url(target), {"confirmed_cut_token": token})
    assert resp.status_code == 302
    assert _seeded(target) == ["Alpha", "Bravo"], "start number order"

    match = Match.objects.get(stage=source, home_team=charlie, away_team=alpha)
    match.home_goals, match.away_goals = 0, 2
    match.home_points = match.away_points = None  # recomputed from goals on save
    match.save()
    assert host_client.post(_url(target)).status_code == 302, "no tie left, no token asked"
    assert _seeded(target) == ["Alpha", "Bravo"]


def test_a_tie_is_found_behind_a_withdrawn_leader_and_not_asked_about_past_the_cut(
    host_client, league
):
    # D and E (ranks 4 and 5) are level at the bracket's cut of 4; A withdrew. The page must
    # appear, and say what the confirm seeds: B, C and D (a withdrawn team is not replaced).
    source, _teams = _six_teams(league, tie=(3, 4), withdraw_leader=True)
    target = _target(league, source, size=4)
    resp = host_client.get(_url(target))
    rows = {r["team"].name: r for r in resp.context["tied_rows"]}
    assert {name: row["qualifies_for_target"] for name, row in rows.items()} == {
        "D": True,
        "E": False,
    }
    token = resp.context["confirmed_cut_token"]
    host_client.post(_url(target), {"confirmed_cut_token": token})
    assert _seeded(target) == ["B", "C", "D"]

    # E and F (ranks 5 and 6) are level, but with A withdrawn the confirm seeds B, C, D
    # whatever is decided between them: no tie page.
    other = LeagueFactory(tournament=league.tournament)
    source, _teams = _six_teams(other, tie=(4, 5), withdraw_leader=True)
    target = _target(other, source, size=4)
    resp = host_client.get(_url(target))
    assert "confirmed_cut_token" not in (resp.context or {})
    assert "Add all 3 teams from" in resp.content.decode()
    host_client.post(_url(target))
    assert _seeded(target) == ["B", "C", "D"]


def test_a_source_without_results_refuses_a_reset_and_still_takes_entries_by_hand(
    host_client, league
):
    source, _teams = _source(league, ["Alpha", "Bravo", "Charlie", "Delta"], [])
    target = _target(league, source)
    state = advance_state(target)
    assert not state.is_eligible and state.reason == "source_no_results"
    assert "has no results yet" in state.reason_copy

    resp = host_client.post(_url(target), follow=True)
    assert any("has no results yet" in m and "by hand" in m for m in _flashes(resp))
    assert not target.entries.exists()
    resp = host_client.get(_url(target), follow=True)
    assert any("has no results yet" in m for m in _flashes(resp))

    team = TeamFactory(league=target.league, name="Hand")
    resp = host_client.post(
        _url(target, "tournament:entry_create"), {"team": team.pk, "group": "", "seed": ""}
    )
    assert resp.status_code == 302
    assert _seeded(target) == ["Hand"]
