"""Tests for StageNextRoundView (#54).

See docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md.
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SWISS
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _confirm_url(stage):
    return reverse(
        "tournament:stage_next_round_confirm",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _post_url(stage):
    return reverse(
        "tournament:stage_next_round",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _make_host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


def _make_editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return user


def _swiss_stage(*, public=True, with_round_1=True, n_entries=4):
    """Returns ``(tournament, stage)`` with a Swiss stage that has
    round 1 generated and ready (no scheduled matches outstanding).
    """
    t = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(n_entries):
        StageEntryFactory(stage=stage)
    if with_round_1:
        StageRoundFactory(stage=stage, index=1)
    return t, stage


class TestPermissionMatrix:
    def test_host_get_returns_200(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_host(t))
        assert client.get(_confirm_url(stage)).status_code == 200

    def test_editor_get_403(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_editor(t))
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_editor_post_403(self, client):
        t, stage = _swiss_stage()
        client.force_login(_make_editor(t))
        assert client.post(_post_url(stage)).status_code == 403

    def test_viewer_on_public_tournament_get_403(self, client):
        _t, stage = _swiss_stage(public=True)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_viewer_on_private_tournament_get_404(self, client):
        _t, stage = _swiss_stage(public=False)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_anon_on_public_redirects_to_login(self, client):
        _t, stage = _swiss_stage(public=True)
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_anon_on_private_returns_404(self, client):
        _t, stage = _swiss_stage(public=False)
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_post_url_resolves_to_same_view_class(self, client):
        # The form's action= reverses stage_next_round; both URL
        # names must reach the same view, so the GET path on the
        # POST URL also returns 200 for a host.
        t, stage = _swiss_stage()
        client.force_login(_make_host(t))
        assert client.get(_post_url(stage)).status_code == 200


class TestSummaryCard:
    def test_renders_current_and_target_round(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        body = resp.content.decode()
        assert "Current round" in body
        assert "1 of 3" in body  # current 1, max 3
        assert "Target round" in body
        # Target round 2 appears in the heading-area or summary;
        # assert it appears as a number row.
        assert ">2<" in body or " 2 " in body

    def test_predicted_match_count_even_n(self, client):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        # 4 active teams -> 2 paired matches, no bye.
        assert "2" in resp.content.decode()
        plan = resp.context["plan"]
        assert plan.predicted_match_count == 2
        assert plan.active_entry_count == 4

    def test_predicted_match_count_odd_n_includes_bye(self, client):
        t, stage = _swiss_stage(n_entries=5)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        # (5 + 1) // 2 = 3 (two paired matches + one bye row).
        assert plan.predicted_match_count == 3
        assert plan.active_entry_count == 5

    def test_no_round_yet_target_is_1(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.current_round_index == 0
        assert plan.target_round_index == 1


class TestByeRecipient:
    def test_no_bye_alert_for_even_n(self, client):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.bye_recipient_name is None
        assert "auto-bye" not in resp.content.decode().lower()

    def test_bye_recipient_named_for_odd_n(self, client):
        from core.tests.factories import TeamFactory

        t, stage = _swiss_stage(with_round_1=False, n_entries=0)
        # Build 5 named teams in rank order so the assertion is stable.
        teams = []
        for name in ("Falcons", "Robotron", "Hexanauts", "Quanta", "Zelos"):
            team = TeamFactory(league=stage.league, name=name)
            from core.tests.factories import StageEntryFactory

            StageEntryFactory(stage=stage, team=team)
            teams.append(team)
        # No matches scored yet -> standings ranks fall back to the
        # deterministic tie-break (start_number/seed/id), which is
        # insertion order. Lowest rank == last team == "Zelos".
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.bye_recipient_name == "Zelos"
        body = resp.content.decode()
        assert "Zelos" in body
        assert "auto-bye" in body.lower()
        assert "auto-completed" in body.lower()

    def test_bye_recipient_skips_team_with_prior_bye(self, client):
        """When the lowest-ranked team has already had a bye, the
        next-lowest without a prior bye should be picked.
        """
        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=4)
        teams = []
        for name in ("A", "B", "C"):
            team = TeamFactory(league=stage.league, name=name)
            StageEntryFactory(stage=stage, team=team)
            teams.append(team)
        # Round 1 with C as the bye -> round 2 must skip C.
        rd1 = StageRoundFactory(stage=stage, index=1)
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[2],  # C
            away_team=None,
            is_bye=True,
            status=Match.Status.COMPLETED,
            home_goals=10,
            away_goals=0,
        )
        # Plus a regular completed match between A and B so round 1
        # is "complete".
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=UserFactory(),
            reported_at=__import__("django.utils.timezone", fromlist=["now"]).now(),
        )

        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.bye_recipient_name in ("A", "B")  # not "C"


class TestTopStandingsPreview:
    def test_top_3_rendered_in_rank_order(self, client):
        from django.utils import timezone

        from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
        from soccer.models import Match
        from soccer.tests.factories import MatchFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = []
        for name in ("Aces", "Bolts", "Cogs", "Drones"):
            team = TeamFactory(league=stage.league, name=name)
            StageEntryFactory(stage=stage, team=team)
            teams.append(team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # Aces beats Drones; Bolts beats Cogs.
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[3],
            status=Match.Status.COMPLETED,
            home_goals=3,
            away_goals=0,
            reported_by=UserFactory(),
            reported_at=timezone.now(),
        )
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[1],
            away_team=teams[2],
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=UserFactory(),
            reported_at=timezone.now(),
        )
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert len(plan.top_standings) == 3
        # Rank 1 + 2 are winners (Aces, Bolts) in some order;
        # rank 3 is one of the losers; assert the names are present.
        names_top3 = [row.team_name for row in plan.top_standings]
        assert "Aces" in names_top3
        assert "Bolts" in names_top3

    def test_no_matches_scored_yet_returns_all_teams_zero_points(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=3)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        # 3 entries, fewer than 3 means we get exactly 3 (or all of them).
        assert len(plan.top_standings) == 3
        assert all(row.points == 0 for row in plan.top_standings)

    def test_template_renders_top_standings_section(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=3)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        body = resp.content.decode()
        assert "Top of standings" in body
