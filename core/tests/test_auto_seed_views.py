from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _source(league, names, results):
    """RR source (order 1) with ``names`` entered; ``results`` are (home, away, hg, ag) indexes."""
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    teams = [
        TeamFactory(league=league, name=name, start_number=i + 1) for i, name in enumerate(names)
    ]
    for team in teams:
        StageEntryFactory(stage=source, team=team)
    reporter = UserFactory()
    for home, away, home_goals, away_goals in results:
        MatchFactory(
            stage=source,
            home_team=teams[home],
            away_team=teams[away],
            status=Match.Status.COMPLETED,
            home_goals=home_goals,
            away_goals=away_goals,
            reported_by=reporter,
            reported_at=timezone.now(),
        )
    return source, teams


def _ranked_source(league, n):
    """T1 > T2 > ... : the lower index wins every pairing 1-0."""
    pairs = [(i, j, 1, 0) for i in range(n) for j in range(i + 1, n)]
    return _source(league, [f"T{i}" for i in range(1, n + 1)], pairs)


def _tied_source(league):
    """Alpha, Bravo, Charlie beat each other in a cycle: tied on every sporting key."""
    return _source(
        league, ["Alpha", "Bravo", "Charlie"], [(0, 1, 1, 0), (1, 2, 1, 0), (2, 0, 1, 0)]
    )


def _target(league, source, size=4):
    target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league, order=2)
    SoccerStageConfigFactory(stage=target, se_bracket_size=size, seed_source_stage=source)
    return target


def _url(stage, name="tournament:entry_populate_from_source"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _seeded(target):
    return list(target.entries.order_by("seed").values_list("team__name", flat=True))


def _flashes(resp):
    return [str(m) for m in resp.context["messages"]]


def test_populates_top_n_and_redirects(host_client, league):
    source, _teams = _ranked_source(league, 6)
    target = _target(league, source)
    resp = host_client.post(_url(target), follow=True)
    assert resp.redirect_chain[-1][0] == _url(target, "tournament:entry_list")
    assert _seeded(target) == ["T1", "T2", "T3", "T4"]
    assert f"Populated 4 seeded entries from {source.name}." in _flashes(resp)


def _target_has_matches(league):
    target = _target(league, _ranked_source(league, 4)[0])
    MatchFactory(stage=target)
    return target


def _no_seed_source(league):
    target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league)
    SoccerStageConfigFactory(stage=target, se_bracket_size=4)
    return target


@pytest.mark.parametrize(
    "build,expected",
    [
        (_target_has_matches, ["reset fixtures before re-seeding"]),
        (_no_seed_source, ["Nothing to reset"]),
    ],
)
def test_service_rejections_are_flashed(host_client, league, build, expected):
    target = build(league)
    [flash] = _flashes(host_client.post(_url(target), follow=True))
    assert all(text in flash for text in expected), flash
    assert not target.entries.exists()


class TestTieAtCut:
    @pytest.fixture
    def tied(self, league):
        source, teams = _tied_source(league)
        return source, teams, _target(league, source, size=2)

    def test_first_post_renders_confirm_without_writing(self, host_client, tied):
        _source, _teams, target = tied
        # Qualification follows the target's own places (a bracket of 2 here).
        resp = host_client.post(_url(target))
        assert resp.status_code == 200
        body = resp.content.decode()
        for text in ("Alpha", "Bravo", "Charlie", "Confirm and populate"):
            assert text in body
        assert (body.count("target-yes"), body.count("target-no")) == (2, 1)
        assert resp.context["confirmed_cut_token"]
        assert not target.entries.exists()

    def test_replaying_the_token_commits_start_number_order(self, host_client, tied):
        _source, _teams, target = tied
        token = host_client.post(_url(target)).context["confirmed_cut_token"]
        resp = host_client.post(_url(target), {"confirmed_cut_token": token})
        assert resp.status_code == 302
        assert _seeded(target) == ["Alpha", "Bravo"]

    @pytest.mark.parametrize("token", [None, "not-a-signed-token"])
    def test_missing_or_forged_token_reshows_confirm(self, host_client, tied, token):
        _source, _teams, target = tied
        data = {"confirmed_cut_token": token} if token else {}
        assert host_client.post(_url(target), data).status_code == 200
        assert not target.entries.exists()

    def test_stale_token_reshows_confirm_when_qualifiers_shift(self, host_client, tied, league):
        source, teams, target = tied
        token = host_client.post(_url(target)).context["confirmed_cut_token"]
        # Same tied set, but a new leader changes who qualifies.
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
        assert not target.entries.exists()

    def test_tie_resolved_before_confirm_commits_without_token(self, host_client, tied):
        source, (alpha, _bravo, charlie), target = tied
        host_client.post(_url(target))
        match = Match.objects.get(stage=source, home_team=charlie, away_team=alpha)
        match.home_goals, match.away_goals = 0, 2
        match.home_points = match.away_points = None  # recomputed from goals on save
        match.save()
        assert host_client.post(_url(target)).status_code == 302
        assert _seeded(target) == ["Alpha", "Bravo"]


class TestResetToSourceConfirm:
    def test_later_stage_get_lists_what_changes_and_writes_nothing(self, host_client, league):
        source, _teams = _ranked_source(league, 6)
        target = _target(league, source)
        StageEntryFactory(stage=target, team=TeamFactory(league=league, name="Stray"), seed=1)
        resp = host_client.get(_url(target))
        body = resp.content.decode()
        assert resp.status_code == 200
        assert "Added (4)" in body and "Removed (1)" in body and "Stray" in body
        assert list(target.entries.values_list("team__name", flat=True)) == ["Stray"]

    def test_first_stage_get_lists_missing_and_withdrawn_teams(self, host_client, league):
        first = StageFactory(league=league, order=1)
        entered = StageEntryFactory(
            stage=first,
            team=TeamFactory(league=league, name="Quit"),
            status=StageEntry.Status.WITHDRAWN,
        )
        TeamFactory(league=league, name="Missing")
        body = host_client.get(_url(first)).content.decode()
        assert "Added (1)" in body and "Missing" in body
        assert "Re-activated (1)" in body and "Quit" in body
        host_client.post(_url(first))
        entered.refresh_from_db()
        assert entered.status == StageEntry.Status.ACTIVE
        assert set(first.entries.values_list("team__name", flat=True)) == {"Quit", "Missing"}

    def test_first_stage_reset_keeps_groups_and_seeds(self, host_client, league):
        first = StageFactory(league=league, order=1)
        kept = StageEntryFactory(stage=first, team=TeamFactory(league=league), group=2, seed=5)
        TeamFactory(league=league)
        host_client.post(_url(first))
        kept.refresh_from_db()
        assert (kept.group, kept.seed) == (2, 5)

    def test_tie_at_the_cut_is_reviewed_on_get(self, host_client, league):
        source, _teams = _tied_source(league)
        target = _target(league, source, size=2)
        resp = host_client.get(_url(target))
        assert resp.status_code == 200
        assert resp.context["confirmed_cut_token"]
        assert not target.entries.exists()

    def test_refused_on_a_stage_with_fixtures(self, host_client, league):
        first = StageFactory(league=league, order=1)
        MatchFactory(stage=first)
        resp = host_client.get(_url(first), follow=True)
        assert any("no longer be reset" in m for m in _flashes(resp))


def test_a_short_supply_seeds_the_teams_there_are(host_client, league):
    """Under-supply never blocks: two teams for a bracket of four seed those two."""
    target = _target(league, _ranked_source(league, 2)[0])
    host_client.post(_url(target), follow=True)
    assert target.entries.count() == 2


def _six_teams(league, *, tie, withdraw_leader=False):
    """A > B > C > D > E > F, except that ``tie`` (two indexes) drew 0-0."""
    results = [(i, j, 0 if (i, j) == tie else 1, 0) for i in range(6) for j in range(i + 1, 6)]
    source, teams = _source(league, list("ABCDEF"), results)
    if withdraw_leader:
        leader = source.entries.get(team=teams[0])
        leader.status = StageEntry.Status.WITHDRAWN
        leader.save()
    return source, teams


class TestTiePage:
    def test_it_shows_the_reset_diff_and_the_groups_warning_before_the_decision(
        self, host_client, league
    ):
        source, _teams = _tied_source(league)
        target = _target(league, source, size=2)
        StageEntryFactory(stage=target, team=TeamFactory(league=league, name="Stray"), group=1)
        resp = host_client.get(_url(target))
        body = resp.content.decode()
        assert "Confirm and populate" in body
        assert "Added (2)" in body and "Removed (1)" in body and "Stray" in body
        assert "Groups set on the current entries are cleared." in body
        assert body.index("Added (2)") < body.index("Confirm and populate")
        assert list(target.entries.values_list("team__name", flat=True)) == ["Stray"]

    def test_the_post_path_shows_the_same_diff(self, host_client, league):
        source, _teams = _tied_source(league)
        target = _target(league, source, size=2)
        StageEntryFactory(stage=target, team=TeamFactory(league=league, name="Stray"), group=1)
        body = host_client.post(_url(target)).content.decode()
        assert "Removed (1)" in body and "Groups set on the current entries are cleared." in body

    def test_a_tie_at_the_cut_is_found_behind_a_withdrawn_leader(self, host_client, league):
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

    def test_a_tie_past_the_cut_is_not_asked_about(self, host_client, league):
        # E and F (ranks 5 and 6) are level, but with A withdrawn the confirm seeds B, C, D
        # whatever is decided between them: no tie page.
        source, _teams = _six_teams(league, tie=(4, 5), withdraw_leader=True)
        target = _target(league, source, size=4)
        resp = host_client.get(_url(target))
        assert "confirmed_cut_token" not in (resp.context or {})
        assert "Add all 3 teams from" in resp.content.decode()
        host_client.post(_url(target))
        assert _seeded(target) == ["B", "C", "D"]


class TestSourceWithoutResults:
    @pytest.fixture
    def unplayed(self, league):
        source, _teams = _source(league, ["Alpha", "Bravo", "Charlie", "Delta"], [])
        return source, _target(league, source)

    def test_a_direct_reset_is_refused_with_a_message(self, host_client, unplayed):
        _source, target = unplayed
        resp = host_client.post(_url(target), follow=True)
        assert any("has no results yet" in m and "by hand" in m for m in _flashes(resp))
        assert not target.entries.exists()

    def test_the_confirm_page_is_refused_too(self, host_client, unplayed):
        _source, target = unplayed
        resp = host_client.get(_url(target), follow=True)
        assert any("has no results yet" in m for m in _flashes(resp))

    def test_entries_can_still_be_added_by_hand(self, host_client, unplayed):
        _source, target = unplayed
        team = TeamFactory(league=target.league, name="Hand")
        resp = host_client.post(
            _url(target, "tournament:entry_create"), {"team": team.pk, "group": "", "seed": ""}
        )
        assert resp.status_code == 302
        assert _seeded(target) == ["Hand"]


class TestRescueStage:
    def test_a_rescue_stage_still_resets_to_the_league_teams(self, host_client, league):
        rescue = LeagueFactory(tournament=league.tournament, league_type="rescue", abbrev="RSC")
        StageFactory(league=rescue, name="Main", order=1)
        challenge = StageFactory(league=rescue, name="Technical Challenge", order=2)
        TeamFactory(league=rescue, name="Robo")
        resp = host_client.get(_url(challenge))
        assert resp.status_code == 200
        assert "Robo" in resp.content.decode() and "team list" in resp.content.decode()
        host_client.post(_url(challenge))
        assert list(challenge.entries.values_list("team__name", flat=True)) == ["Robo"]


class TestLeaguePageAdvanceLink:
    """mrshu's notes on #442: what the league page offers next."""

    def test_a_frozen_target_gets_no_advance_link(self, league):
        from soccer.services.advance import advance_state

        source, _teams = _ranked_source(league, 4)
        target = _target(league, source)
        StageEntryFactory(stage=target, frozen_at=timezone.now() + timedelta(days=1))
        state = advance_state(target)
        assert not state.is_eligible and state.reason == "target_frozen"

    def test_a_source_without_matches_is_not_advanceable_and_says_why(self, league):
        from soccer.services.advance import advance_state

        source, _teams = _source(league, ["A", "B", "C", "D"], [])
        state = advance_state(_target(league, source))
        assert not state.is_eligible and state.reason == "source_no_results"
        assert "has no results yet" in state.reason_copy
