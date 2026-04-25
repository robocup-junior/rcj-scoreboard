"""Tests for StageGenerateFixturesView (#53).

See docs/superpowers/specs/2026-04-24-fixture-generation-ui-design.md.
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
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _confirm_url(stage):
    return reverse(
        "tournament:stage_generate_fixtures_confirm",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _post_url(stage):
    return reverse(
        "tournament:stage_generate_fixtures_confirm",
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


def _rr_stage_with_entries(n=4):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    for _ in range(n):
        StageEntryFactory(stage=stage)
    return t, stage


class TestGetConfirmPage:
    def test_host_gets_200(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 200


class TestPermissionMatrix:
    def test_editor_get_403(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_editor(t))
        assert client.get(_confirm_url(stage)).status_code == 403

    def test_editor_post_403(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_editor(t))
        assert client.post(_post_url(stage)).status_code == 403

    def test_viewer_get_404(self, client):
        # Private tournament; anon/unrelated user can't see it.
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(UserFactory())  # no membership
        assert client.get(_confirm_url(stage)).status_code == 404

    def test_viewer_post_404(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        client.force_login(UserFactory())
        assert client.post(_post_url(stage)).status_code == 404

    def test_anon_get_redirects_to_login(self, client):
        _t, stage = _rr_stage_with_entries()
        resp = client.get(_confirm_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_anon_post_redirects_to_login(self, client):
        _t, stage = _rr_stage_with_entries()
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

    def test_put_not_allowed(self, client):
        t, stage = _rr_stage_with_entries()
        client.force_login(_make_host(t))
        assert client.put(_post_url(stage)).status_code == 405


class TestBuildPlanRoundRobin:
    def test_happy_path_rr_single_leg(self, client):
        t, stage = _rr_stage_with_entries(n=4)
        client.force_login(_make_host(t))
        resp = client.get(_confirm_url(stage))
        plan = resp.context["plan"]
        assert plan.stage_type_display.lower().startswith("round")
        assert plan.generator_name == "generate_round_robin"
        assert plan.active_entry_count == 4
        # 4 teams, rr_legs=1, single group → C(4,2) = 6 matches.
        assert plan.predicted_match_count == 6
        # 4 teams, single group → n-1 = 3 rounds.
        assert plan.predicted_round_count == 3
        assert plan.can_generate is True
        # All preconditions should be ok (no warn/fail).
        assert all(p.status == "ok" for p in plan.preconditions)

    def test_rr_two_legs_doubles_count(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=2)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.predicted_match_count == 12  # 6 * 2
        assert plan.predicted_round_count == 6  # (n-1) * rr_legs

    def test_rr_missing_rr_legs_is_fail(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        # Intentionally NO SoccerStageConfig.
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["Round-robin format"] == "fail"

    def test_rr_invalid_rr_legs_is_fail(self, client):
        """Regression: _berger_pairings_for_group silently treats
        rr_legs > 1 as 2. Corrupted rows with rr_legs=3 would show a
        3x predicted count in the UI but the generator would only
        emit 2 legs. Validate against SUPPORTED_RR_LEGS in both
        places so a bad row fails visibly.

        The DB CHECK constraint prevents writing rr_legs=3 via the ORM,
        so we use mock.patch to simulate an in-memory corrupted config.
        """
        from unittest.mock import patch

        from soccer.models import SoccerStageConfig

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(4):
            StageEntryFactory(stage=stage)

        client.force_login(_make_host(t))
        # Patch the rr_legs property on the model class to return 3,
        # simulating a corrupted in-memory config object.
        with patch.object(
            SoccerStageConfig, "rr_legs", new_callable=lambda: property(lambda self: 3)
        ):
            plan = client.get(_confirm_url(stage)).context["plan"]

        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels.get("Round-robin format") == "fail"

    def test_rr_group_of_1_is_warn_and_still_can_generate(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, group=1)
        StageEntryFactory(stage=stage, group=1)
        StageEntryFactory(stage=stage, group=2)  # solo
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        # Warn row, but still OK overall — single-entry group contributes 0.
        assert plan.can_generate is True
        assert plan.predicted_match_count == 1
        # Uneven groups → round count elided.
        assert plan.predicted_round_count is None

    def test_rr_existing_matches_is_fail(self, client):
        from soccer.tests.factories import MatchFactory

        t, stage = _rr_stage_with_entries()
        MatchFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["No existing matches"] == "fail"

    @pytest.mark.parametrize(
        "rr_legs,n,expected_matches,expected_rounds",
        [
            (1, 3, 3, 3),  # C(3,2)=3 pairings, 3 rounds (odd-n)
            (1, 4, 6, 3),  # C(4,2)=6 pairings, 3 rounds (even-n control)
            (1, 5, 10, 5),  # C(5,2)=10 pairings, 5 rounds (odd-n)
            (1, 7, 21, 7),  # C(7,2)=21 pairings, 7 rounds (odd-n)
            (2, 3, 6, 6),
            (2, 4, 12, 6),  # even-n control
            (2, 5, 20, 10),
            (2, 7, 42, 14),
        ],
    )
    def test_rr_predicted_matrix_matches_generator_output(
        self,
        client,
        rr_legs,
        n,
        expected_matches,
        expected_rounds,
    ):
        """Closed-form prediction must match what the Berger generator
        actually emits, across the rr_legs x n matrix most in-scope.
        Pins the §15 formula-drift risk.
        """
        from soccer.fixtures import generate_round_robin
        from soccer.models import Match

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=rr_legs)
        for _ in range(n):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))

        # Predicted plan (before generation).
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.predicted_match_count == expected_matches
        assert plan.predicted_round_count == expected_rounds

        # Generate and assert the generator produces the same count.
        generate_round_robin(stage)
        assert Match.objects.filter(stage=stage).count() == expected_matches

    def test_rr_declared_group_with_all_withdrawn_is_fail(self, client):
        """Regression: the generator's `_active_entries_by_group`
        enumerates every declared group; a group with all-withdrawn
        entries shows as empty-bucket and raises
        FixtureGenerationError at POST time. The UI planner must
        surface this BEFORE the host clicks Generate.
        """
        from core.models import StageEntry as _SE

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        # Group 1: 3 active.
        for _ in range(3):
            StageEntryFactory(stage=stage, group=1)
        # Group 2: 2 withdrawn, 0 active.
        for _ in range(2):
            StageEntryFactory(stage=stage, group=2, status=_SE.Status.WITHDRAWN)

        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]

        # Group 2 should surface as a fail precondition even though
        # _active_group_sizes only holds group 1.
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels.get("Group 2") == "fail", labels
        assert plan.can_generate is False


class TestBuildPlanSingleElim:
    def _se_stage(self, *, bracket=4, n_teams=4, has_bronze=False):
        t = TournamentFactory(is_public=True, has_third_place_match=has_bronze)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=bracket)
        for _ in range(n_teams):
            StageEntryFactory(stage=stage)
        return t, stage

    def test_happy_path_se_4_teams(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=4, has_bronze=False)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.generator_name == "generate_single_elim"
        assert plan.active_entry_count == 4
        # 4-team bracket, no bronze: 2 SF + 1 F = 3 matches; 2 rounds.
        assert plan.predicted_match_count == 3
        assert plan.predicted_round_count == 2
        assert plan.can_generate is True

    def test_bronze_adds_one_match_one_round(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=4, has_bronze=True)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        # 2 SF + 1 F + 1 3RD = 4 matches; rounds includes the 3rd-place.
        assert plan.predicted_match_count == 4
        assert plan.predicted_round_count == 3

    def test_too_few_teams_is_fail(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=1)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["Active entries within bracket"] == "fail"

    def test_too_many_teams_is_fail(self, client):
        t, stage = self._se_stage(bracket=4, n_teams=8)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False

    def test_missing_bracket_size_is_fail(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        # Intentionally no SoccerStageConfig.
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["Bracket size"] == "fail"

    def test_se_undersized_field_is_ok_and_pred_includes_byes(self, client):
        """Fewer teams than the bracket (e.g. bracket=8, T=5) is a
        valid SE configuration: the planner propagates real teams
        through R1 byes into R2. Predicted match count must reflect
        the collapsed bracket, not C(teams, 2).
        """
        from soccer.fixtures import generate_single_elim
        from soccer.models import Match

        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=8)
        for _ in range(5):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))

        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is True

        # Generate and assert the prediction matches the planner.
        generate_single_elim(stage)
        actual = Match.objects.filter(stage=stage).count()
        assert plan.predicted_match_count == actual

    @pytest.mark.parametrize(
        "bracket,n_teams,has_bronze,expected_matches,expected_rounds",
        [
            # Full-field base cases (match_count already covered; pin round_count too).
            (4, 4, False, 3, 2),  # 2 SF + 1 F = 2 rounds
            (4, 4, True, 4, 3),  # + 3RD = 3 rounds
            (8, 8, False, 7, 3),  # 4 QF + 2 SF + 1 F = 3 rounds
            (8, 8, True, 8, 4),  # + 3RD = 4 rounds
            # Undersized — early rounds collapse; log2() would overstate.
            (8, 2, False, 1, 1),  # only F emitted
            (8, 3, False, 2, 2),  # 1 SF + 1 F; the other SF collapses
            (16, 2, False, 1, 1),  # only F
            (16, 4, False, 3, 2),  # 2 SF + 1 F; QF + R16 collapse
            (16, 5, False, 4, 3),  # 1 QF + 2 SF + 1 F; other R16s collapse
        ],
    )
    def test_se_predicted_rounds_matches_generator_output(
        self,
        client,
        bracket,
        n_teams,
        has_bronze,
        expected_matches,
        expected_rounds,
    ):
        """Regression: SE predicted_rounds used to be log2(bracket_size),
        which over-counts rounds in undersized brackets where early
        rounds collapse via byes. Derive rounds from emitted specs
        instead.
        """
        from soccer.fixtures import generate_single_elim
        from soccer.models import Match

        t = TournamentFactory(
            is_public=True,
            has_third_place_match=has_bronze,
        )
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=bracket)
        for _ in range(n_teams):
            StageEntryFactory(stage=stage)

        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.predicted_match_count == expected_matches
        assert plan.predicted_round_count == expected_rounds

        # Run the real generator and confirm the match count matches
        # the prediction — same invariant the RR matrix test pins.
        generate_single_elim(stage)
        assert Match.objects.filter(stage=stage).count() == expected_matches


class TestBuildPlanSwiss:
    def _swiss_stage(self, *, n=4, swiss_rounds=3):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=swiss_rounds)
        for _ in range(n):
            StageEntryFactory(stage=stage)
        return t, stage

    def test_happy_path_even_n(self, client):
        t, stage = self._swiss_stage(n=4)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.generator_name == "generate_swiss_round"
        assert plan.active_entry_count == 4
        assert plan.predicted_match_count == 2  # 4//2
        # R1-only action: exactly 1 round is produced by this POST.
        assert plan.predicted_round_count == 1
        assert plan.can_generate is True
        assert all(p.status in {"ok", "warn"} for p in plan.preconditions)

    def test_odd_n_warns_about_bye(self, client):
        t, stage = self._swiss_stage(n=5)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        # Bye counted in the predicted count.
        assert plan.predicted_match_count == 3  # (5+1)//2
        assert plan.can_generate is True
        warns = [p for p in plan.preconditions if p.status == "warn"]
        assert any("bye" in p.detail.lower() for p in warns)

    def test_too_few_entries_fail(self, client):
        t, stage = self._swiss_stage(n=1)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False

    def test_existing_matches_is_fail_r1_only_gate(self, client):
        from soccer.tests.factories import MatchFactory

        t, stage = self._swiss_stage(n=4)
        round1 = StageRoundFactory(stage=stage, index=1)
        MatchFactory(stage=stage, stage_round=round1)  # any pre-existing match blocks R1.
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["No existing matches"] == "fail"
        # Detail copy must explain where R2+ regeneration actually lives
        # so the host knows why this view refuses.
        fail_row = next(
            p for p in plan.preconditions if p.label == "No existing matches" and p.status == "fail"
        )
        assert "separate action" in fail_row.detail.lower() or "unfreeze" in fail_row.detail.lower()

    def test_missing_swiss_rounds_fail(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        plan = client.get(_confirm_url(stage)).context["plan"]
        assert plan.can_generate is False
        labels = {p.label: p.status for p in plan.preconditions}
        assert labels["Number of Swiss rounds"] == "fail"


class TestPostHappyPath:
    def test_post_rr_creates_matches_and_freezes(self, client):
        from core.models import StageEntry as _SE
        from soccer.models import Match

        t, stage = _rr_stage_with_entries(n=4)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert resp["Location"].endswith("/entries/")
        assert Match.objects.filter(stage=stage).count() == 6
        # All active entries frozen by the generator.
        assert (
            stage.entries.filter(
                status=_SE.Status.ACTIVE,
                frozen_at__isnull=True,
            ).count()
            == 0
        )

    def test_post_swiss_r1_creates_stage_round_and_matches(self, client):
        from core.models import StageRound
        from soccer.models import Match

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert StageRound.objects.filter(stage=stage, index=1).exists()
        assert Match.objects.filter(stage=stage).count() == 2

    def test_post_se_creates_matches(self, client):
        from soccer.models import Match

        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 302
        assert Match.objects.filter(stage=stage).count() == 3

    def test_post_flashes_match_count(self, client):
        from django.urls import reverse

        t, stage = _rr_stage_with_entries(n=4)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage), follow=True)
        autoplace_url = reverse(
            "tournament:stage_autoplace_confirm",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
        messages_list = [m.message for m in resp.context["messages"]]
        assert any("Generated 6 matches" in m for m in messages_list)
        # Flash now contains a real link to the autoplace confirm page,
        # not the "(coming soon)" stub.
        assert not any("coming soon" in m for m in messages_list)
        assert any(autoplace_url in m for m in messages_list)
        assert any("Auto-place the schedule" in m for m in messages_list)


class TestPostErrorRerender:
    def test_fixture_generation_error_rerenders_with_inline_message(
        self,
        client,
        monkeypatch,
    ):
        from core import fixture_generation_views
        from soccer.fixtures import FixtureGenerationError
        from soccer.models import Match

        t, stage = _rr_stage_with_entries(n=4)

        def _boom(stage, *, actor=None):
            raise FixtureGenerationError("boom: simulated failure")

        monkeypatch.setattr(fixture_generation_views, "generate_fixtures", _boom)
        client.force_login(_make_host(t))
        resp = client.post(_post_url(stage))
        assert resp.status_code == 200
        # _first_message extracts the first message from ValidationError.messages.
        assert resp.context["error_message"] == "boom: simulated failure"
        assert Match.objects.filter(stage=stage).count() == 0
        # Plan is still in context so the confirm page renders fully.
        assert resp.context["plan"] is not None


class TestSummarise:
    """Unit tests for the Match-count summariser that branches on the
    per-type generator return shape. The view's success flash depends
    on this returning the correct count including any bye row.
    """

    def test_list_of_matches_returns_len(self):
        from core.fixture_generation_views import _summarise

        # Plain list[Match] shape (what RR/SE return). Use small ints
        # as stand-ins — _summarise doesn't touch the objects.
        assert _summarise([1, 2, 3]) == 3
        assert _summarise([]) == 0

    def test_stage_round_counts_including_bye(self, client):
        """Odd-N Swiss round creates a bye Match (is_bye=True). The
        summariser must count it so the success flash says "3 matches"
        not "2 matches" for N=5.
        """
        from core.fixture_generation_views import _summarise
        from soccer.fixtures import generate_swiss_round
        from soccer.models import Match

        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(5):
            StageEntryFactory(stage=stage)

        stage_round = generate_swiss_round(stage)
        # Sanity: 3 Match rows including the bye for odd N=5.
        assert Match.objects.filter(stage=stage).count() == 3
        assert Match.objects.filter(stage=stage, is_bye=True).count() == 1

        assert _summarise(stage_round) == 3

    def test_stage_round_count_is_race_free(self, client):
        """Regression: previously _summarise re-queried `result.matches.count()`
        AFTER the generator committed, so a concurrent unfreeze that
        landed between commit and flash-build could under-report. The
        generator now stashes the count on the returned StageRound
        instance; even if every match for the stage is wiped before
        _summarise runs, the stashed count survives.
        """
        from core.fixture_generation_views import _summarise
        from soccer.fixtures import generate_swiss_round
        from soccer.models import Match

        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)

        stage_round = generate_swiss_round(stage)
        # Simulate a concurrent unfreeze that wiped the matches AFTER
        # the generator transaction committed but BEFORE _summarise ran.
        Match.objects.filter(stage=stage).delete()

        # Stashed count is race-free.
        assert _summarise(stage_round) == 2
