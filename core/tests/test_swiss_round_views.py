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
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import (
    MatchFactory,
    SoccerStageConfigFactory,
    make_swiss_stage_with_completed_round_1,
)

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

    When ``with_round_1=True`` (the default), round 1 is populated with
    completed matches so the "previous round complete" precondition passes.
    The guard now rejects empty StageRound rows, so we must not leave round
    1 matchless when we intend the stage to be in a "ready to generate
    round 2" state.
    """
    from django.utils import timezone

    t = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    entries = [StageEntryFactory(stage=stage) for _ in range(n_entries)]
    if with_round_1:
        rd1 = StageRoundFactory(stage=stage, index=1)
        # Pair entries round-robin style into completed matches so the
        # precondition "previous round complete" is satisfied.
        teams = [e.team for e in entries]
        reporter = UserFactory()
        for i in range(0, len(teams) - 1, 2):
            MatchFactory(
                stage=stage,
                stage_round=rd1,
                home_team=teams[i],
                away_team=teams[i + 1],
                status=Match.Status.COMPLETED,
                home_goals=1,
                away_goals=0,
                reported_by=reporter,
                reported_at=timezone.now(),
            )
        # If odd number of teams, last team gets a bye.
        if len(teams) % 2 == 1:
            MatchFactory(
                stage=stage,
                stage_round=rd1,
                home_team=teams[-1],
                away_team=None,
                is_bye=True,
                status=Match.Status.COMPLETED,
                home_goals=10,
                away_goals=0,
            )
    return t, stage


#: The canonical "Swiss stage with a complete round 1" fixture lives
#: in soccer.tests.factories.make_swiss_stage_with_completed_round_1.
#: New tests import it directly. The thin wrapper this file used to
#: carry was removed -- it added a layer of indirection that hid the
#: canonical name from grep.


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

    def test_superuser_with_no_membership_can_access(self, client):
        # `can_edit_tournament` returns True for any superuser
        # regardless of membership. Pin the behaviour so a future
        # refactor of core.scopes that revoked the superuser shortcut
        # would surface as a failing permission test.
        from core.tests.factories import UserFactory

        _t, stage = _swiss_stage()
        superuser = UserFactory(is_superuser=True)
        client.force_login(superuser)
        assert client.get(_confirm_url(stage)).status_code == 200

    def test_region_admin_for_tournament_region_can_access(self, client):
        # A region admin whose region contains the tournament can
        # edit it (per `core.scopes.can_edit_tournament`). Pin this
        # so the region-admin shortcut survives refactors.
        from core.models import RegionAdmin
        from core.tests.factories import UserFactory

        t, stage = _swiss_stage()
        ra_user = UserFactory()
        RegionAdmin.objects.create(user=ra_user, region=t.region)
        client.force_login(ra_user)
        assert client.get(_confirm_url(stage)).status_code == 200

    def test_region_admin_for_other_region_returns_404_or_403(self, client):
        # Region admin for a DIFFERENT region must NOT bypass the
        # permission gate. Public tournament: viewer rules apply
        # (visible -> 403). Pin both visibility and authorization.
        from core.models import RegionAdmin
        from core.tests.factories import RegionFactory, UserFactory

        _t, stage = _swiss_stage(public=True)
        other_region = RegionFactory()
        ra_user = UserFactory()
        RegionAdmin.objects.create(user=ra_user, region=other_region)
        client.force_login(ra_user)
        assert client.get(_confirm_url(stage)).status_code == 403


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
        t, stage = _swiss_stage(with_round_1=False, n_entries=0)
        # Build 5 named teams in rank order so the assertion is stable.
        teams = []
        for name in ("Falcons", "Robotron", "Hexanauts", "Quanta", "Zelos"):
            team = TeamFactory(league=stage.league, name=name)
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
        from django.utils import timezone

        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=UserFactory(),
            reported_at=timezone.now(),
        )

        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.bye_recipient_name in ("A", "B")  # not "C"


class TestTopStandingsPreview:
    def test_top_3_rendered_in_rank_order(self, client):
        from django.utils import timezone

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
        # Use with_round_1=False: stage not yet started, so all points are 0.
        # (with_round_1=True now creates completed matches, so winners have
        # non-zero points — that's correct fixture behaviour, not this test's
        # concern.)
        t, stage = _swiss_stage(with_round_1=False, n_entries=3)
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

    def test_withdrawn_team_excluded_from_preview(self, client):
        """A withdrawn team that legitimately ranks high in the
        standings (because it earned points before withdrawing) MUST
        NOT appear in the next-round confirm page's top-3 preview --
        the host's mental model is "who is going into round N+1 at
        the top", and a withdrawn team is not.
        """
        from django.utils import timezone

        from core.models import StageEntry

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        # Four teams: A wins (will withdraw); B, C, D continue.
        teams = []
        for name in ("A_winner", "B_active", "C_active", "D_active"):
            team = TeamFactory(league=stage.league, name=name)
            StageEntryFactory(stage=stage, team=team)
            teams.append(team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # A beats B 5-0; C beats D 1-0. After round 1: A has 3 pts,
        # B has 0 pts, C has 3 pts, D has 0 pts.
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.COMPLETED,
            home_goals=5,
            away_goals=0,
            reported_by=UserFactory(),
            reported_at=timezone.now(),
        )
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[2],
            away_team=teams[3],
            status=Match.Status.COMPLETED,
            home_goals=1,
            away_goals=0,
            reported_by=UserFactory(),
            reported_at=timezone.now(),
        )
        # Now A withdraws. A still has its earned standings row.
        stage.entries.filter(team=teams[0]).update(status=StageEntry.Status.WITHDRAWN)

        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        names_in_preview = [row.team_name for row in plan.top_standings]
        assert "A_winner" not in names_in_preview
        assert set(names_in_preview) <= {"B_active", "C_active", "D_active"}
        # Body must NOT contain the withdrawn team's name in the
        # standings panel area. Tighter assertion would scope to the
        # `<ol class="standings-preview">` block, but the team name is
        # specific enough not to collide elsewhere.
        body = resp.content.decode()
        # Find the "Top of standings" panel and assert the withdrawn
        # team name doesn't appear within it.
        start = body.find('<div class="panel-title">Top of standings</div>')
        end = body.find("</ol>", start)
        assert start != -1 and end != -1
        panel_html = body[start:end]
        assert "A_winner" not in panel_html


def _label_status(plan, label):
    """Return the status of the precondition row with the given label.

    Raises ``AssertionError`` if no precondition row has that label.
    The earlier ``return None`` form silently swallowed label
    renames in build_next_round_plan: a test asserting
    ``_label_status(plan, "Round 1 generated") == "fail"`` would
    pass vacuously after a rename to "Round 1 has been generated"
    because ``None == "fail"`` is False -- matching the explicit
    fail assertion ``!= "fail"`` would also pass. Raise instead so
    a label drift surfaces as a loud failure.
    """
    available = [p.label for p in plan.preconditions]
    for p in plan.preconditions:
        if p.label == p_label_for(label):
            return p.status
    raise AssertionError(f"No precondition with label {label!r}. Available: {available!r}")


def p_label_for(label):
    """Pass-through identity used to centralise label resolution.

    Inlined for now (one source of truth for label strings is the
    view module). If precondition labels ever get extracted to a
    shared constants module, this is the single call site to
    update.
    """
    return label


class TestPreconditions:
    def test_all_green_on_happy_swiss_stage(self, client):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.can_generate is True
        statuses = [p.status for p in plan.preconditions]
        assert "fail" not in statuses
        # Submit must NOT be disabled.
        assert b"disabled" not in resp.content

    def test_non_swiss_stage_fails_stage_type_check(self, client):
        from soccer.models import STAGE_TYPE_ROUND_ROBIN

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Stage is Swiss") == "fail"
        assert plan.can_generate is False

    def test_missing_swiss_rounds_fails(self, client):
        from soccer.models import SoccerStageConfig

        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        # Null out swiss_rounds without violating CheckConstraints
        # by deleting the config row entirely (the planner treats
        # "no config" the same as "swiss_rounds None").
        SoccerStageConfig.objects.filter(stage=stage).delete()
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Number of Swiss rounds") == "fail"
        assert plan.can_generate is False

    def test_active_below_2_fails(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=1)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "At least 2 active entries") == "fail"
        assert plan.can_generate is False

    def test_no_round_1_yet_fails(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Round 1 has been generated") == "fail"
        assert plan.can_generate is False

    def test_previous_round_incomplete_fails(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # One scheduled (i.e. unplayed) match in round 1.
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.SCHEDULED,
        )
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Previous round complete") == "fail"
        # Issue copy must mention round and outstanding count.
        for p in plan.preconditions:
            if p.label == "Previous round complete":
                assert "Round 1" in p.detail
                assert "scheduled match" in p.detail
                break
        assert plan.can_generate is False

    def test_max_rounds_reached_fails(self, client):
        t, stage = _swiss_stage(with_round_1=True, n_entries=4)
        # swiss_rounds_max defaulted to 3; bump current to 3 so target=4 exceeds.
        StageRoundFactory(stage=stage, index=2)
        StageRoundFactory(stage=stage, index=3)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Within max rounds") == "fail"
        for p in plan.preconditions:
            if p.label == "Within max rounds":
                assert "exceeds" in p.detail
                assert "3" in p.detail  # the configured max
                break
        assert plan.can_generate is False

    def test_all_teams_had_a_bye_fails(self, client):
        """Odd N where every active team has already had a bye."""
        from django.utils import timezone

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=10)
        teams = [TeamFactory(league=stage.league, name=f"T{i}") for i in range(3)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        # Three rounds, each with a different bye recipient. After
        # round 3, every team has had a bye; round 4 with N=3 cannot
        # produce a valid bye.
        for i, team in enumerate(teams, start=1):
            rd = StageRoundFactory(stage=stage, index=i)
            MatchFactory(
                stage=stage,
                stage_round=rd,
                home_team=team,
                away_team=None,
                is_bye=True,
                status=Match.Status.COMPLETED,
                home_goals=10,
                away_goals=0,
            )
            # Add a "real" match between the other two teams so the
            # round looks complete.
            others = [x for x in teams if x is not team]
            MatchFactory(
                stage=stage,
                stage_round=rd,
                home_team=others[0],
                away_team=others[1],
                status=Match.Status.COMPLETED,
                home_goals=2,
                away_goals=0,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
            )
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        # Bye-candidate row only appears for odd N; all 3 had bye -> fail.
        assert _label_status(plan, "Bye candidate available") == "fail"
        assert plan.can_generate is False

    def test_empty_previous_round_fails_with_distinct_copy(self, client):
        """An empty (zero-match) round 1 must NOT be reported as 'complete';
        it must surface a distinct fail row pointing at hand-created state.
        """
        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        # Hand-create an empty round 1 (no matches).
        StageRoundFactory(stage=stage, index=1)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert _label_status(plan, "Previous round complete") == "fail"
        for p in plan.preconditions:
            if p.label == "Previous round complete":
                assert "no matches" in p.detail.lower()
                assert "hand-created" in p.detail.lower()
                break
        assert plan.can_generate is False

    def test_disabled_submit_when_any_fail(self, client):
        t, stage = _swiss_stage(with_round_1=False, n_entries=1)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        # The submit button must carry the `disabled` attribute.
        assert b"disabled" in resp.content


class TestPostHappyPath:
    def test_post_creates_round_n_plus_1_and_redirects_to_progress(self, client):
        from core.models import StageRound

        t, league, stage, _teams = make_swiss_stage_with_completed_round_1(n_entries=4)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        # Redirects to the Progress page.
        progress_url = reverse(
            "soccer:stage_progress",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert resp["Location"] == progress_url
        # New StageRound with index=2 exists.
        assert StageRound.objects.filter(stage=stage, index=2).exists()
        # Two paired matches in round 2 (4 teams, no bye).
        rd2 = StageRound.objects.get(stage=stage, index=2)
        assert rd2.matches.filter(is_bye=False).count() == 2
        assert rd2.matches.filter(is_bye=True).count() == 0

    def test_success_flash_links_to_autoplace(self, client):
        from django.contrib.messages import get_messages

        t, league, stage, _teams = make_swiss_stage_with_completed_round_1(
            name_prefix="U", n_entries=4
        )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage), follow=False)
        # follow=False keeps messages on this response's request.
        msgs = list(get_messages(resp.wsgi_request))
        assert len(msgs) == 1
        flash_text = str(msgs[0])
        assert "round 2" in flash_text.lower()
        assert "2 matches" in flash_text
        autoplace_url = reverse(
            "tournament:stage_autoplace_confirm",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert autoplace_url in flash_text
        assert "Auto-place" in flash_text

    def test_post_with_odd_n_creates_bye_match(self, client):
        from django.utils import timezone

        from core.models import StageRound

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=4)
        teams = [TeamFactory(league=stage.league, name=f"V{i}") for i in range(3)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=None,
            is_bye=True,
            status=Match.Status.COMPLETED,
            home_goals=10,
            away_goals=0,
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
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        rd2 = StageRound.objects.get(stage=stage, index=2)
        assert rd2.matches.filter(is_bye=True).count() == 1
        assert rd2.matches.filter(is_bye=False).count() == 1


class TestPostErrorRerender:
    def test_monkeypatched_error_renders_inline(self, client, monkeypatch):
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))

        def boom(stage, *, actor=None):
            from soccer.fixtures import FixtureGenerationError

            raise FixtureGenerationError("boom")

        monkeypatch.setattr("core.swiss_round_views.generate_swiss_round", boom)
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        assert b"boom" in resp.content
        # Plan still rendered (regression: `_context()` recomputed on error path).
        assert "plan" in resp.context

    def test_validation_error_from_match_save_renders_inline(self, client, monkeypatch):
        """A ValidationError raised mid-generation (e.g. from
        Match.save()._validate) must re-render the confirm page with
        the message inline, not propagate to a 500.

        FixtureGenerationError is-a ValidationError, so this test pins
        the broader catch -- not just FixtureGenerationError -- by
        raising plain ValidationError.
        """
        from django.core.exceptions import ValidationError

        # _swiss_stage(n_entries=4) already creates round 1 with 2
        # completed matches, so all preconditions pass. We just
        # monkeypatch the generator to raise plain ValidationError.
        t, stage = _swiss_stage(n_entries=4)

        def boom(stage, *, actor=None):
            raise ValidationError("boom-from-match-save")

        monkeypatch.setattr("core.swiss_round_views.generate_swiss_round", boom)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        assert b"boom-from-match-save" in resp.content

    def test_integrity_error_renders_generic_message_and_logs(self, client, monkeypatch, caplog):
        """An IntegrityError from the generator (e.g. unique-constraint
        race) must NOT show the raw exception text to the host (could
        leak schema details). The host gets a generic actionable
        message; the real exception lands in logs at ERROR.
        """
        import logging

        from django.db import IntegrityError

        from core.models import StageRound

        # _swiss_stage(n_entries=4) sets up a ready-to-generate stage
        # (round 1 complete, all preconditions green). The generator is
        # monkeypatched to raise IntegrityError before any DB write.
        t, stage = _swiss_stage(n_entries=4)

        def boom(stage, *, actor=None):
            raise IntegrityError("UNIQUE constraint failed: secret-schema-detail")

        monkeypatch.setattr("core.swiss_round_views.generate_swiss_round", boom)
        client.force_login(_make_host(t))
        with caplog.at_level(logging.ERROR, logger="core.swiss_round_views"):
            resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        # Generic message visible to host; raw IntegrityError text NOT visible.
        body = resp.content.decode()
        assert "database integrity error" in body.lower()
        assert "contact an operator" in body.lower()
        assert "secret-schema-detail" not in body  # raw exception text suppressed
        # ERROR log captured for monitoring.
        assert any(
            "IntegrityError" in rec.getMessage() and "secret-schema-detail" in rec.getMessage()
            for rec in caplog.records
        )
        # No StageRound created on the rejected POST.
        assert not StageRound.objects.filter(stage=stage, index=2).exists()

    def test_real_generator_raises_when_round_n_incomplete(self, client):
        from core.models import StageRound

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # One scheduled match -> previous round NOT complete; the
        # generator should raise when we POST.
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.SCHEDULED,
        )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        body = resp.content.decode()
        # The generator's error mentions the round number and unplayed count.
        assert "round 1" in body.lower()
        # No round 2 created.
        assert not StageRound.objects.filter(stage=stage, index=2).exists()

    def test_unexpected_validation_error_is_logged_at_error(self, client, monkeypatch, caplog):
        """A plain ValidationError (NOT a FixtureGenerationError
        subclass) is treated as an unexpected generator bug -- still
        re-rendered inline, but ALSO logged at ERROR for monitoring.
        FixtureGenerationError continues to log nothing (expected
        domain rejection).
        """
        import logging

        from django.core.exceptions import ValidationError

        # _swiss_stage(n_entries=4) already creates round 1 with 2
        # completed matches so all preconditions pass -- no extra
        # round setup needed.
        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))

        def boom_unexpected(stage, *, actor=None):
            # Plain ValidationError -- NOT FixtureGenerationError.
            raise ValidationError("unexpected-from-match-save")

        monkeypatch.setattr("core.swiss_round_views.generate_swiss_round", boom_unexpected)
        with caplog.at_level(logging.ERROR, logger="core.swiss_round_views"):
            resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        # Inline message visible to host.
        assert b"unexpected-from-match-save" in resp.content
        # ERROR log captured for monitoring.
        assert any(
            "Unexpected ValidationError" in rec.getMessage()
            and "unexpected-from-match-save" in rec.getMessage()
            for rec in caplog.records
        )

    def test_fixture_generation_error_does_not_log_at_error(self, client, monkeypatch, caplog):
        """FixtureGenerationError is the expected domain-rejection
        path -- inline re-render only, no ERROR-level log noise. The
        previous test pinned that ERROR is logged for plain
        ValidationError; this one is the negative regression guard.
        """
        import logging

        from soccer.fixtures import FixtureGenerationError

        t, stage = _swiss_stage(n_entries=4)
        client.force_login(_make_host(t))

        def boom_domain(stage, *, actor=None):
            raise FixtureGenerationError("domain-rejection")

        monkeypatch.setattr("core.swiss_round_views.generate_swiss_round", boom_domain)
        with caplog.at_level(logging.ERROR, logger="core.swiss_round_views"):
            resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        # No ERROR-level log records from our module.
        records_from_us = [
            rec
            for rec in caplog.records
            if rec.name == "core.swiss_round_views" and rec.levelno >= logging.ERROR
        ]
        assert records_from_us == []


class TestPostPreconditionEnforcement:
    """Server-side enforcement of failing preconditions on POST.

    The disabled submit button is advisory UI; a direct curl POST or
    a stale tab must still be rejected with the same reason the host
    would have seen on GET. The cleanest way to break this is to
    POST round-2 generation against a stage that has no round 1.
    """

    def test_post_rejects_when_no_round_1(self, client):
        from core.models import StageRound

        t, stage = _swiss_stage(with_round_1=False, n_entries=4)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        # Behavioural assertions: 200 response (re-render, not 302),
        # the planner reports the round-1 precondition as failing,
        # and no StageRound was persisted. Earlier this test pinned
        # the literal copy "Generate round 1 from Entries first"; that
        # broke whenever the UX wording changed even though the
        # behaviour was correct. Pin the precondition label and the
        # generic submission-blocked banner instead.
        assert resp.status_code == 200
        plan = resp.context["plan"]
        assert _label_status(plan, "Round 1 has been generated") == "fail"
        assert plan.can_generate is False
        assert b"Submission blocked" in resp.content
        assert not StageRound.objects.filter(stage=stage).exists()

    def test_post_rejects_when_previous_round_incomplete(self, client):
        from core.models import StageRound

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # One scheduled match -> round 1 incomplete.
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.SCHEDULED,
        )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        body = resp.content.decode()
        assert "scheduled match" in body
        # No round 2 created.
        assert not StageRound.objects.filter(stage=stage, index=2).exists()

    def test_post_rejects_when_max_rounds_reached(self, client):
        """When current_round_index == swiss_rounds_max, a POST must
        be rejected by the "Within max rounds" precondition. Rounds
        1-3 are populated with real completed matches so the
        empty-round / previous-round-complete checks all pass; the
        only failing precondition is the max-rounds one.
        """
        from django.utils import timezone

        from core.models import StageRound

        t, _league, stage, teams = make_swiss_stage_with_completed_round_1(
            name_prefix="X", n_entries=4
        )
        # Add rounds 2 + 3 with completed matches so swiss_rounds_max
        # is reached cleanly without tripping any other precondition.
        for round_index in (2, 3):
            rd = StageRoundFactory(stage=stage, index=round_index)
            for home, away in ((teams[0], teams[1]), (teams[2], teams[3])):
                MatchFactory(
                    stage=stage,
                    stage_round=rd,
                    home_team=home,
                    away_team=away,
                    status=Match.Status.COMPLETED,
                    home_goals=1,
                    away_goals=0,
                    reported_by=UserFactory(),
                    reported_at=timezone.now(),
                )
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        plan = resp.context["plan"]
        # The ONLY failing precondition is the max-rounds one.
        fails = [p for p in plan.preconditions if p.status == "fail"]
        assert [p.label for p in fails] == ["Within max rounds"]
        body = resp.content.decode()
        assert "exceeds configured max" in body
        # No round 4 created.
        assert not StageRound.objects.filter(stage=stage, index=4).exists()
