"""Tests for the advance-stage flow (#51)."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    VenueFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    SoccerStageConfigFactory,
    VenueAvailabilityFactory,
)

pytestmark = pytest.mark.django_db


def _preview_url(tournament, league, stage):
    return reverse(
        "soccer:advance_preview",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _confirm_url(tournament, league, stage):
    return reverse(
        "soccer:advance_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _report_url(tournament, league, stage):
    return reverse(
        "soccer:advance_report",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


class TestAdvanceUrlsResolve:
    def test_preview_url_resolves_to_200_for_host(self, host_client_for):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client = host_client_for(t).client
        assert client.get(_preview_url(t, league, stage)).status_code == 200

    def test_report_url_resolves_to_200_for_host(self, host_client_for):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client = host_client_for(t).client
        assert client.get(_report_url(t, league, stage)).status_code == 200


class TestAdvancePermissions:
    def _private(self):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        return t, league, stage

    def test_host_gets_200_preview(self, host_client_for):
        t, league, stage = self._private()
        client = host_client_for(t).client
        assert client.get(_preview_url(t, league, stage)).status_code == 200

    def test_host_gets_200_report(self, host_client_for):
        t, league, stage = self._private()
        client = host_client_for(t).client
        assert client.get(_report_url(t, league, stage)).status_code == 200

    def test_editor_gets_403_preview(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_editor_gets_403_confirm(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.post(_confirm_url(t, league, stage)).status_code == 403

    def test_editor_gets_403_report(self, client):
        t, league, stage = self._private()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        client.force_login(user)
        assert client.get(_report_url(t, league, stage)).status_code == 403

    def test_non_member_on_public_gets_403(self, client):
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        viewer = UserFactory()
        client.force_login(viewer)
        assert client.get(_preview_url(t, league, stage)).status_code == 403

    def test_anon_private_gets_404(self, client):
        t, league, stage = self._private()
        assert client.get(_preview_url(t, league, stage)).status_code == 404

    def test_anon_public_redirects_to_login(self, client):
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        resp = client.get(_preview_url(t, league, stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_stage_under_wrong_league_gives_404(self, host_client_for):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        stage_under_a = StageFactory(league=league_a)
        client = host_client_for(t).client
        url = reverse(
            "soccer:advance_preview",
            kwargs={"slug": t.slug, "abbrev": league_b.abbrev, "pk": stage_under_a.pk},
        )
        assert client.get(url).status_code == 404

    def test_confirm_rejects_get(self, host_client_for):
        t, league, stage = self._private()
        client = host_client_for(t).client
        assert client.get(_confirm_url(t, league, stage)).status_code == 405


def _make_advanceable_stage_pair(
    *,
    source_team_count=4,
    se_bracket_size=4,
    source_complete=True,
    source_all_draws=False,
    has_third_place_match=False,
):
    """Build a tournament with:
      - one RR source stage (order=1), ``source_team_count`` teams
      - one SE target stage (order=2), SoccerStageConfig with
        ``se_bracket_size`` and ``seed_source_stage`` pointing back

    Toggles:
      - ``source_complete`` — if True every RR pairing is COMPLETED
        with deterministic per-team goal differentials (team index 0
        → rank 1). If False, matches stay SCHEDULED.
      - ``source_all_draws`` — if True every COMPLETED match is 1-1
        (tie-at-cut fixture: all teams tied on sporting keys,
        fallback resolves by start number).
      - ``has_third_place_match`` — Tournament-level default; False
        in this helper so SE bracket sizes don't trip bronze.

    Returns ``(tournament, league, source_stage, target_stage, teams)``.
    """
    t = TournamentFactory(
        is_public=False,
        has_third_place_match=has_third_place_match,
    )
    league = LeagueFactory(tournament=t)
    source = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
    target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
    SoccerStageConfigFactory(
        stage=target,
        se_bracket_size=se_bracket_size,
        seed_source_stage=source,
    )
    teams = [
        TeamFactory(league=league, name=f"Team{idx}", start_number=idx)
        for idx in range(1, source_team_count + 1)
    ]
    for team in teams:
        StageEntryFactory(stage=source, team=team)
    pairings = [(teams[i], teams[j]) for i in range(len(teams)) for j in range(i + 1, len(teams))]
    for seq, (home, away) in enumerate(pairings, start=1):
        kwargs = {
            "stage": source,
            "group": 1,
            "sequence": seq,
            "home_team": home,
            "away_team": away,
            "status": Match.Status.COMPLETED if source_complete else Match.Status.SCHEDULED,
        }
        if source_complete:
            if source_all_draws:
                home_goals, away_goals = 1, 1
                home_points, away_points = 1, 1
            else:
                home_wins = teams.index(home) < teams.index(away)
                home_goals = 2 if home_wins else 0
                away_goals = 0 if home_wins else 2
                home_points = 3 if home_wins else 0
                away_points = 0 if home_wins else 3
            kwargs.update(
                home_goals=home_goals,
                away_goals=away_goals,
                home_points=home_points,
                away_points=away_points,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
            )
        MatchFactory(**kwargs)
    return t, league, source, target, teams


class TestAdvancePreviewStandings:
    def test_preview_shows_team_names(self, host_client_for):
        t, league, _source, target, teams = _make_advanceable_stage_pair()
        client = host_client_for(t).client
        resp = client.get(_preview_url(t, league, target))
        assert resp.status_code == 200
        html = resp.content.decode()
        for team in teams:
            assert team.name in html

    def test_preview_marks_cut_line(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=6,
            se_bracket_size=4,
        )
        client = host_client_for(t).client
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert 'data-qualifies="true"' in html
        assert 'data-qualifies="false"' in html
        assert 'data-cut="true"' in html


class TestAdvancePreviewWarnings:
    def test_under_supply_flag_renders(self, host_client_for):
        # Bracket 8, only 4 teams available → under-supply.
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=8,
        )
        client = host_client_for(t).client
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert "Under-supply" in html
        # Confirm form absent on under-supply. Target the confirm
        # button specifically; the base template renders unrelated
        # logout <button type="submit">s in the topbar/sidebar.
        assert 'name="confirmed_cut_token"' not in html
        assert 'name="confirm"' not in html

    def test_tie_at_cut_renders_warning_and_token(self, host_client_for):
        # 4 teams, all 1-1 draws, bracket 2 → 4-way tie at sporting
        # keys, fallback resolves 2-of-4 → tie_at_cut=True.
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=2,
            source_all_draws=True,
        )
        # Smoke check the fixture actually triggers a tie.
        from soccer.advance_views import _advance_state

        state = _advance_state(target)
        assert state.tie_at_cut is True, "fixture must produce a tie at cut"

        client = host_client_for(t).client
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert "start number" in html  # copy from _cut_warning.html
        assert 'name="confirmed_cut_token"' in html

    def test_happy_path_no_token_in_form(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair()
        client = host_client_for(t).client
        resp = client.get(_preview_url(t, league, target))
        html = resp.content.decode()
        assert 'name="confirmed_cut_token"' not in html
        # Confirm button present.
        assert 'name="confirm"' in html or 'type="submit"' in html


class TestAdvanceConfirmHappyPath:
    def test_confirm_seeds_generates_redirects_to_report(self, host_client_for):
        # 4 teams, bracket 4, no bronze → 2 SFs + 1 final = 3 matches.
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=4,
        )
        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/report/" in resp.url

        assert target.entries.count() == 4
        se_matches = Match.objects.filter(stage=target)
        assert se_matches.count() == 3

        # Render the report.
        report_resp = client.get(resp.url)
        assert report_resp.status_code == 200
        report_html = report_resp.content.decode()
        assert "4" in report_html  # entries seeded
        assert "3" in report_html  # matches generated

    def test_confirm_ignores_autoplace_failures_leaving_report(self, host_client_for):
        """Happy path does NOT require venues/referees. Without them,
        autoplace returns an AutoplaceReport with placed_count=0 and
        unplaced populated. Seed + fixture gen still stand."""
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=4,
        )
        client = host_client_for(t).client
        client.post(_confirm_url(t, league, target))
        assert target.entries.count() == 4
        assert Match.objects.filter(stage=target).count() == 3


class TestAdvanceConfirmTieAtCut:
    def test_no_token_on_tied_source_redirects_to_preview(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=2,
            source_all_draws=True,
        )
        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/preview/" in resp.url
        assert target.entries.count() == 0

    def test_matching_token_advances(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=2,
            source_all_draws=True,
        )
        from core.auto_seed_views import _serialize_cut_snapshot
        from soccer.advance_views import _advance_state

        state = _advance_state(target)
        assert state.tie_at_cut is True
        token = _serialize_cut_snapshot(state.cut_snapshot)

        client = host_client_for(t).client
        resp = client.post(
            _confirm_url(t, league, target),
            data={"confirmed_cut_token": token},
        )
        assert resp.status_code == 302
        assert "advance/report/" in resp.url
        assert target.entries.count() == 2

    def test_bad_token_redirects_to_preview(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=2,
            source_all_draws=True,
        )
        client = host_client_for(t).client
        resp = client.post(
            _confirm_url(t, league, target),
            data={"confirmed_cut_token": "not-a-valid-signed-token"},
        )
        assert resp.status_code == 302
        assert "advance/preview/" in resp.url
        assert target.entries.count() == 0


class TestAdvanceConfirmRejections:
    def test_under_supply_rejection_renders_report(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=8,
        )
        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/report/" in resp.url
        assert target.entries.count() == 0
        report_html = client.get(resp.url).content.decode()
        assert "seed" in report_html.lower()
        # Report renders _supply_short_message verbatim: cites the bracket
        # size (N=8) vs available teams (A=4) — the actual supply-short
        # signal a host reads in production.
        assert "N=8" in report_html and "A=4" in report_html

    def test_target_with_existing_matches_rejects(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        report_html = client.get(resp.url).content.decode()
        assert "seed" in report_html.lower()
        assert target.entries.count() == 0

    def test_non_adjacent_target_rejected_by_confirm_guard(self, host_client_for):
        """The preview refuses non-adjacent targets; AdvanceConfirmView
        must refuse them too. auto_seed_from_source itself would
        happily seed a non-adjacent config, so the view guard is the
        one preventing that class of misuse."""
        t, league, _source, target, _teams = _make_advanceable_stage_pair()
        # Insert a middle stage between source (order=1) and target
        # (order=2), bumping target to order=3 — now non-adjacent.
        # Bump target first to free up order=2 (unique per league).
        target.order = 3
        target.save(update_fields=["order"])
        StageFactory(
            league=league,
            stage_type=STAGE_TYPE_ROUND_ROBIN,
            order=2,
        )
        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        # Zero entries committed — guard runs BEFORE auto_seed.
        assert target.entries.count() == 0
        assert Match.objects.filter(stage=target).count() == 0
        report_html = client.get(resp.url).content.decode()
        assert "direct-next" in report_html.lower() or "invariants" in report_html.lower()

    def test_fixture_generation_failure_keeps_entries(self, host_client_for, monkeypatch):
        """Step 2 failure after step 1 succeeds: seed entries persist
        (committed by the service's own atomic block), no fixtures
        exist, report names the failed step."""
        from soccer.fixtures.errors import FixtureGenerationError

        t, league, _source, target, _teams = _make_advanceable_stage_pair()

        def boom(stage, *, actor=None):
            raise FixtureGenerationError("synthetic generator failure")

        monkeypatch.setattr(
            "soccer.advance_views.generate_single_elim",
            boom,
        )
        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        # Step 1 WROTE: 4 entries seeded.
        assert target.entries.count() == 4
        # Step 2 FAILED: no matches in the target.
        assert Match.objects.filter(stage=target).count() == 0
        report_html = client.get(resp.url).content.decode()
        assert "generate" in report_html.lower()
        assert "synthetic generator failure" in report_html

    def test_autoplace_value_error_routes_to_report(self, host_client_for, monkeypatch):
        """Step 3 can raise ValueError for schedule-template config
        errors (auto-placement disabled, invalid timezone). The
        pipeline must catch and route to report, not 500."""
        t, league, _source, target, _teams = _make_advanceable_stage_pair()

        def boom(stage, *, mode="fill", actor=None):
            raise ValueError("auto-placement disabled in template")

        monkeypatch.setattr(
            "soccer.advance_views.autoplace_stage",
            boom,
        )
        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        # Step 1 + 2 both committed.
        assert target.entries.count() == 4
        assert Match.objects.filter(stage=target).count() == 3
        # Step 3 routes to report with failed_step=autoplace.
        report_html = client.get(resp.url).content.decode()
        assert "autoplace" in report_html.lower()
        assert "auto-placement disabled in template" in report_html


class TestAdvanceConfirmPlacementIntegration:
    """End-to-end advance with real venue + ref provisioning. Verifies
    step 3 actually places at least one match when the scheduling
    graph is solvable for at least one SF."""

    def test_partial_placement_reports_placed_and_unplaced(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=4,
        )

        # One venue with a day-long window.
        venue = VenueFactory(tournament=t)
        VenueAvailabilityFactory(
            venue=venue,
            date=t.start_date,
            starts_at=dt.time(9, 0),
            ends_at=dt.time(17, 0),
        )
        # One ref with league eligibility and a wide availability window.
        ref = RefereeFactory(tournament=t)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        day_start = timezone.make_aware(dt.datetime.combine(t.start_date, dt.time(9, 0)))
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - dt.timedelta(hours=1),
            ends_at=day_start + dt.timedelta(hours=8),
        )

        client = host_client_for(t).client
        resp = client.post(_confirm_url(t, league, target))
        assert resp.status_code == 302
        assert "advance/report/" in resp.url

        # Seeds + fixtures persisted.
        assert target.entries.count() == 4
        se_matches = Match.objects.filter(stage=target)
        assert se_matches.count() == 3  # 2 SFs + final (no bronze)

        # Assert DB state: both SFs placed with a venue + scheduled_start;
        # final stays unscheduled because its teams are not resolved yet.
        placed_sfs = Match.objects.filter(
            stage=target,
            scheduled_start__isnull=False,
            venue__isnull=False,
        )
        assert placed_sfs.count() == 2, (
            f"expected 2 SFs placed, got {placed_sfs.count()} — check venue/ref provisioning"
        )
        final_match = (
            Match.objects.filter(stage=target)
            .exclude(pk__in=placed_sfs.values_list("pk", flat=True))
            .get()
        )
        assert final_match.scheduled_start is None

        # Report HTML reflects the same counts.
        report_html = client.get(resp.url).content.decode()
        assert "2 matches placed" in report_html
        # Final appears in the unplaced list with teams_not_resolved.
        assert "teams_not_resolved" in report_html


class TestLeagueDetailAdvanceCta:
    def _league_detail_url(self, tournament, league):
        return reverse(
            "tournament:league_detail",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev},
        )

    def test_eligible_source_renders_primary_cta(self, host_client_for):
        t, league, _source, _target, _teams = _make_advanceable_stage_pair()
        client = host_client_for(t).client
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" in html
        assert "Advance" in html

    def test_incomplete_source_shows_progress_hint(self, host_client_for):
        t, league, _source, _target, _teams = _make_advanceable_stage_pair(
            source_complete=False,
        )
        client = host_client_for(t).client
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "outstanding" in html.lower()
        assert "progress/" in html

    def test_target_with_matches_shows_disabled_cta(self, host_client_for):
        t, league, _source, target, _teams = _make_advanceable_stage_pair()
        MatchFactory(stage=target, sequence=1, code="SOC#2:F")
        client = host_client_for(t).client
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "disabled" in html.lower() or "already" in html.lower()

    def test_stage_without_next_stage_shows_no_cta(self, host_client_for):
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        client = host_client_for(t).client
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html

    def test_target_without_config_shows_disabled_cta(self, host_client_for):
        # Target exists but has no SoccerStageConfig → TARGET_NO_CONFIG.
        t = TournamentFactory(is_public=False, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        client = host_client_for(t).client
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html
        assert "disabled" in html.lower() or "unavailable" in html.lower()

    def test_under_supply_shows_disabled_cta(self, host_client_for):
        t, league, _source, _target, _teams = _make_advanceable_stage_pair(
            source_team_count=4,
            se_bracket_size=8,
        )
        client = host_client_for(t).client
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html
        assert "disabled" in html.lower() or "unavailable" in html.lower()

    def test_editor_sees_no_cta(self, client):
        """The Advance flow is host-only; editors see the source
        standings + manage entries, but no Advance affordance."""
        t, league, _source, _target, _teams = _make_advanceable_stage_pair()
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=t, role="editor")
        client.force_login(editor)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html

    def test_public_viewer_sees_no_cta(self, client):
        """Non-members on a public tournament see stages but must not
        see a host-only Advance button."""
        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
        target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
        SoccerStageConfigFactory(
            stage=target,
            se_bracket_size=2,
            seed_source_stage=source,
        )
        viewer = UserFactory()
        client.force_login(viewer)
        resp = client.get(self._league_detail_url(t, league))
        html = resp.content.decode()
        assert "advance/preview/" not in html


class TestAdvancePreviewQueryBudget:
    def test_preview_query_count_bounded(self, host_client_for, django_assert_max_num_queries):
        t, league, _source, target, _teams = _make_advanceable_stage_pair(
            source_team_count=8,
            se_bracket_size=8,
        )
        client = host_client_for(t).client
        client.get(_preview_url(t, league, target))  # warm
        # Ceiling: auth + session + middleware + tournament/league/
        # stage fetches + target config + source fetch + standings
        # (matches + entries) + _detect_cut_tie (pure) + template.
        # Adjust upward only if queries are legitimate, never to
        # paper over an N+1.
        with django_assert_max_num_queries(45):
            assert client.get(_preview_url(t, league, target)).status_code == 200
