from unittest.mock import patch
from urllib.parse import quote

import pytest
from django.urls import reverse

from core.models import StageEntry, StageRound
from core.tests.factories import StageEntryFactory, StageFactory, StageRoundFactory
from core.views.league import _fixture_summaries
from soccer.fixtures import (
    FixtureGenerationError,
    generate_round_robin,
    generate_single_elim,
    generate_swiss_round,
    plan_fixtures,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.views.fixtures import build_plan, generated_match_count

pytestmark = pytest.mark.django_db


@pytest.fixture
def make_stage(league):
    def make(stage_type=STAGE_TYPE_ROUND_ROBIN, n=4, groups=None, **config):
        stage = StageFactory(league=league, stage_type=stage_type)
        if config:
            SoccerStageConfigFactory(stage=stage, **config)
        for group in groups or [None] * n:
            StageEntryFactory(stage=stage, group=group)
        return stage

    return make


def _url(stage, name="tournament:stage_generate_fixtures_confirm"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _fp(stage):
    """The fingerprint the stage's preview carries now (a POST must send one)."""
    return plan_fixtures(stage).fingerprint()


def _statuses(plan):
    return {p.label: p.status for p in plan.preconditions}


class TestRoundRobinPlan:
    def test_happy_path_page(self, host_client, make_stage):
        stage = make_stage(rr_legs=1)
        resp = host_client.get(_url(stage))
        plan = resp.context["plan"]
        assert plan.stage_type_display == "Round Robin"
        assert (plan.active_entry_count, plan.predicted_match_count) == (4, 6)
        assert plan.predicted_round_count == 3
        assert plan.can_run
        assert all(p.status == "ok" for p in plan.preconditions)
        body = resp.content.decode()
        assert "This will freeze the participant list." in body
        assert "Matches to create" in body
        assert "6 · 3 rounds" in body
        assert "Generator" not in body and "Predicted" not in body

    @pytest.mark.parametrize(
        "legs,n,matches,rounds",
        [(1, 4, 6, 3), (2, 4, 12, 6)],
    )
    def test_prediction_matches_generator(self, make_stage, legs, n, matches, rounds):
        stage = make_stage(n=n, rr_legs=legs)
        plan = build_plan(stage)
        assert (plan.predicted_match_count, plan.predicted_round_count) == (matches, rounds)
        generate_round_robin(stage)
        assert Match.objects.filter(stage=stage).count() == matches

    def test_missing_legs_fails(self, make_stage):
        plan = build_plan(make_stage())
        assert _statuses(plan)["Round-robin format"] == "fail"
        assert not plan.can_run

    def test_unsupported_legs_fails(self, make_stage):
        # The DB CHECK forbids rr_legs=3, so fake a corrupted in-memory config.
        stage = make_stage(rr_legs=1)
        with patch.object(SoccerStageConfig, "rr_legs", property(lambda self: 3)):
            plan = build_plan(stage)
        assert _statuses(plan)["Round-robin format"] == "fail"
        assert not plan.can_run

    def test_solo_group_warns_and_uneven_groups_hide_round_count(self, make_stage):
        plan = build_plan(make_stage(groups=[1, 1, 2], rr_legs=1))
        assert _statuses(plan)["Group 2"] == "warn"
        assert plan.can_run
        assert (plan.predicted_match_count, plan.predicted_round_count) == (1, None)

    def test_all_withdrawn_group_fails(self, make_stage):
        stage = make_stage(groups=[1, 1, 1], rr_legs=1)
        for _ in range(2):
            StageEntryFactory(stage=stage, group=2, status=StageEntry.Status.WITHDRAWN)
        plan = build_plan(stage)
        assert _statuses(plan)["Group 2"] == "fail"
        assert not plan.can_run

    def test_no_entries_fails(self, make_stage):
        plan = build_plan(make_stage(n=0, rr_legs=1))
        assert _statuses(plan)["At least one active entry"] == "fail"
        assert not plan.can_run

    @pytest.mark.parametrize("groups", [[None], [1, 2]])
    def test_fewer_than_two_playing_entries_fails(self, make_stage, groups):
        plan = build_plan(make_stage(groups=groups, rr_legs=1))
        assert _statuses(plan)["At least 2 active entries in a group"] == "fail"
        assert plan.predicted_match_count == 0
        assert not plan.can_run


class TestSingleElimPlan:
    @pytest.mark.parametrize(
        "bracket,n,bronze,matches,rounds",
        [
            # The third-place match shares the final's round, as on the league page.
            (4, 4, True, 4, 2),
            (8, 8, False, 7, 3),
            (8, 8, True, 8, 3),
            # Undersized: early rounds collapse, so log2(bracket) would overcount.
            (8, 2, False, 1, 1),
            (8, 5, False, 4, 3),
            (16, 2, False, 1, 1),
        ],
    )
    def test_prediction_matches_generator(
        self, tournament, make_stage, bracket, n, bronze, matches, rounds
    ):
        tournament.has_third_place_match = bronze
        tournament.save()
        stage = make_stage(STAGE_TYPE_SINGLE_ELIM, n=n, se_bracket_size=bracket)
        plan = build_plan(stage)
        assert plan.can_run
        assert (plan.predicted_match_count, plan.predicted_round_count) == (matches, rounds)
        generate_single_elim(stage)
        assert Match.objects.filter(stage=stage).count() == matches
        # The league page counts the generated bracket the same way.
        assert _fixture_summaries(stage.league, [stage])[stage.pk].round_count == rounds

    @pytest.mark.parametrize("n", [0, 1, 8])
    def test_entry_count_outside_bracket_fails(self, make_stage, n):
        plan = build_plan(make_stage(STAGE_TYPE_SINGLE_ELIM, n=n, se_bracket_size=4))
        assert _statuses(plan)["Active entries within bracket"] == "fail"
        assert not plan.can_run

    def test_missing_bracket_size_fails_without_derived_row(self, make_stage):
        plan = build_plan(make_stage(STAGE_TYPE_SINGLE_ELIM))
        assert _statuses(plan) == {"Bracket size": "fail", "No existing matches": "ok"}


class TestPageAndFinalThirdPlans:
    @pytest.mark.parametrize(
        ("knockout_format", "bracket", "n", "third", "matches", "rounds"),
        [
            ("page_playoff", 3, 3, False, 2, 2),
            ("page_playoff", 4, 4, True, 3, 2),
            ("page_playoff", 4, 3, True, 2, 2),
            ("final_third", 4, 4, True, 2, 1),
        ],
    )
    def test_prediction_matches_generator(
        self, make_stage, knockout_format, bracket, n, third, matches, rounds
    ):
        stage = make_stage(
            STAGE_TYPE_SINGLE_ELIM,
            n=n,
            se_bracket_size=bracket,
            knockout_format=knockout_format,
            third_place_match=third,
        )
        plan = build_plan(stage)
        assert plan.can_run
        assert (plan.predicted_match_count, plan.predicted_round_count) == (matches, rounds)
        generate_single_elim(stage)
        assert Match.objects.filter(stage=stage).count() == matches
        assert _fixture_summaries(stage.league, [stage])[stage.pk].round_count == rounds

    @pytest.mark.parametrize(
        ("knockout_format", "bracket", "n", "message"),
        [
            ("page_playoff", 3, 2, "at least 3 teams"),
            ("final_third", 4, 3, "exactly 4 teams"),
        ],
    )
    def test_too_few_teams_fails_with_host_copy(
        self, make_stage, knockout_format, bracket, n, message
    ):
        stage = make_stage(
            STAGE_TYPE_SINGLE_ELIM,
            n=n,
            se_bracket_size=bracket,
            knockout_format=knockout_format,
        )
        plan = build_plan(stage)
        assert not plan.can_run
        check = next(c for c in plan.preconditions if c.label == "Active entries within bracket")
        assert message in check.detail

    def test_the_format_is_named_in_the_size_check(self, make_stage):
        stage = make_stage(
            STAGE_TYPE_SINGLE_ELIM, n=3, se_bracket_size=3, knockout_format="page_playoff"
        )
        size = next(c for c in build_plan(stage).preconditions if c.label == "Bracket size")
        assert size.detail == "Page playoff (3 teams)"


class TestSwissPlan:
    def test_even_n(self, make_stage):
        plan = build_plan(make_stage(STAGE_TYPE_SWISS, swiss_rounds=3))
        assert (plan.predicted_match_count, plan.predicted_round_count) == (2, 1)
        assert plan.can_run
        assert all(p.status == "ok" for p in plan.preconditions)

    def test_odd_n_warns_about_bye(self, make_stage):
        plan = build_plan(make_stage(STAGE_TYPE_SWISS, n=5, swiss_rounds=3))
        assert plan.predicted_match_count == 3
        assert plan.can_run
        assert "bye" in next(p for p in plan.preconditions if p.status == "warn").detail

    def test_too_few_entries_fail(self, make_stage):
        plan = build_plan(make_stage(STAGE_TYPE_SWISS, n=1, swiss_rounds=3))
        assert _statuses(plan)["At least 2 active entries"] == "fail"

    def test_missing_rounds_fail(self, make_stage):
        plan = build_plan(make_stage(STAGE_TYPE_SWISS))
        assert _statuses(plan)["Number of Swiss rounds"] == "fail"
        assert not plan.can_run


def test_unknown_stage_type_fails(make_stage):
    stage = make_stage(n=0)
    stage.stage_type = "mystery_format"
    plan = build_plan(stage)
    assert [(p.label, p.status) for p in plan.preconditions] == [("Supported stage type", "fail")]
    assert not plan.can_run


def _withdrawn_group(stage):
    for _ in range(2):
        StageEntryFactory(stage=stage, group=2, status=StageEntry.Status.WITHDRAWN)


def _existing_match(stage):
    MatchFactory(stage=stage)


_EDIT = "tournament:stage_edit"
_ENTRIES = "tournament:entry_list"


class TestFixLinks:
    @pytest.mark.parametrize(
        ("stage_type", "n", "config", "tweak", "label", "url_name", "loops_back"),
        [
            (STAGE_TYPE_ROUND_ROBIN, 4, {}, None, "Round-robin format", _EDIT, True),
            (STAGE_TYPE_ROUND_ROBIN, 0, {"rr_legs": 1}, None, "At least one active entry",
             _ENTRIES, False),
            (STAGE_TYPE_ROUND_ROBIN, 0, {"rr_legs": 1}, _withdrawn_group, "Group 2", _ENTRIES,
             False),
            (STAGE_TYPE_ROUND_ROBIN, 4, {"rr_legs": 1}, _existing_match, "No existing matches",
             "tournament:stage_unfreeze", False),
            (STAGE_TYPE_SWISS, 4, {}, None, "Number of Swiss rounds", _EDIT, True),
            (STAGE_TYPE_SWISS, 1, {"swiss_rounds": 3}, None, "At least 2 active entries",
             _ENTRIES, False),
            (STAGE_TYPE_SINGLE_ELIM, 4, {}, None, "Bracket size", _EDIT, True),
            (STAGE_TYPE_SINGLE_ELIM, 8, {"se_bracket_size": 4}, None,
             "Active entries within bracket", _ENTRIES, False),
        ],
    )  # fmt: skip
    def test_failing_row_links_to_its_fix(
        self, make_stage, stage_type, n, config, tweak, label, url_name, loops_back
    ):
        stage = make_stage(stage_type, n=n, **config)
        if tweak:
            tweak(stage)
        [row] = [p for p in build_plan(stage).preconditions if p.label == label]
        assert row.status == "fail"
        assert row.fix_url.startswith(_url(stage, url_name))
        assert row.fix_label
        # Only the stage edit form honours ``next``, so only its link round-trips here.
        assert (f"next={quote(_url(stage), safe='')}" in row.fix_url) is loops_back

    def test_unsupported_legs_links_to_the_stage_form(self, make_stage):
        stage = make_stage(rr_legs=1)
        with patch.object(SoccerStageConfig, "rr_legs", property(lambda self: 3)):
            row = build_plan(stage).preconditions[0]
        assert (row.label, row.status) == ("Round-robin format", "fail")
        assert row.fix_url.startswith(_url(stage, _EDIT))

    def test_passing_rows_and_unknown_type_carry_no_link(self, make_stage):
        assert all(p.fix_url is None for p in build_plan(make_stage(rr_legs=1)).preconditions)
        stage = make_stage(n=0)
        stage.stage_type = "mystery_format"
        assert build_plan(stage).preconditions[0].fix_url is None

    def test_confirm_page_renders_the_link(self, host_client, make_stage):
        stage = make_stage()
        body = host_client.get(_url(stage)).content.decode()
        assert f'href="{_url(stage, _EDIT)}?next=' in body
        assert "Edit stage settings" in body


class TestPost:
    @pytest.mark.parametrize(
        "stage_type,config,expected",
        [
            (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1}, 6),
            (STAGE_TYPE_SWISS, {"swiss_rounds": 3}, 2),
            (STAGE_TYPE_SINGLE_ELIM, {"se_bracket_size": 4}, 4),
        ],
    )
    def test_generates_freezes_and_links_autoplace(
        self, host_client, make_stage, stage_type, config, expected
    ):
        stage = make_stage(stage_type, **config)
        resp = host_client.post(_url(stage), {"fingerprint": _fp(stage)}, follow=True)
        fixtures_url = _url(stage, "tournament:entry_list") + "#fixtures"
        assert resp.redirect_chain[-1][0] == fixtures_url
        # A Swiss stage also gets its later rounds as pairing-pending rows (2 per round).
        planned_ahead = 4 if stage_type == STAGE_TYPE_SWISS else 0
        assert Match.objects.filter(stage=stage).count() == expected + planned_ahead
        assert not stage.entries.filter(
            status=StageEntry.Status.ACTIVE, frozen_at__isnull=True
        ).exists()
        [message] = [str(m) for m in resp.context["messages"]]
        assert f"Generated {expected} matches." in message
        assert f'<a href="{_url(stage, "tournament:stage_autoplace_confirm")}">' in message
        assert "Schedule these matches." in message
        assert f'<a href="{fixtures_url}">View fixtures</a>' in message
        if stage_type == STAGE_TYPE_SWISS:
            assert StageRound.objects.filter(stage=stage, index=1).exists()

    def test_generation_error_rerenders_inline(self, host_client, make_stage, monkeypatch):
        def boom(stage, *, actor=None, fingerprint=None, edits=None):
            raise FixtureGenerationError("boom: simulated failure")

        monkeypatch.setattr("soccer.views.fixtures.generate_fixtures", boom)
        stage = make_stage(rr_legs=1)
        resp = host_client.post(_url(stage), {"fingerprint": "x"})
        assert resp.status_code == 200
        assert resp.context["error_message"] == "boom: simulated failure"
        assert b"Generation failed." in resp.content
        assert resp.context["plan"] is not None
        assert not Match.objects.filter(stage=stage).exists()

    def test_single_round_robin_entry_shows_error_and_freezes_nothing(
        self, host_client, make_stage
    ):
        stage = make_stage(n=1, rr_legs=1)
        resp = host_client.post(_url(stage), {"fingerprint": "x"})
        assert resp.status_code == 200
        assert "at least 2 active entries" in resp.context["error_message"]
        assert b"Generation failed." in resp.content
        assert not Match.objects.filter(stage=stage).exists()
        assert not stage.entries.filter(frozen_at__isnull=False).exists()

    def test_two_round_robin_entries_generate(self, host_client, make_stage):
        stage = make_stage(n=2, rr_legs=1)
        assert build_plan(stage).can_run
        resp = host_client.post(_url(stage), {"fingerprint": _fp(stage)}, follow=True)
        assert resp.redirect_chain[-1][0] == _url(stage, "tournament:entry_list") + "#fixtures"
        assert Match.objects.filter(stage=stage).count() == 1
        assert not stage.entries.filter(frozen_at__isnull=True).exists()


class TestGeneratedMatchCount:
    def test_list_result(self):
        assert generated_match_count([1, 2, 3]) == 3

    def test_swiss_round_counts_bye_and_survives_a_later_wipe(self, make_stage):
        stage = make_stage(STAGE_TYPE_SWISS, n=5, swiss_rounds=3)
        stage_round = generate_swiss_round(stage)
        assert Match.objects.filter(stage=stage, is_bye=True).count() == 1
        # The stashed count is captured in-transaction, so a racing unfreeze can't lower it.
        Match.objects.filter(stage=stage).delete()
        assert generated_match_count(stage_round) == 3

    def test_hand_built_round_falls_back_to_a_query(self, make_stage):
        stage = make_stage(STAGE_TYPE_SWISS, swiss_rounds=3)
        stage_round = StageRoundFactory(stage=stage, index=1)
        MatchFactory(stage=stage, stage_round=stage_round)
        assert generated_match_count(stage_round) == 1


class TestPreviewPairings:
    @pytest.mark.parametrize(
        ("stage_type", "config"),
        [
            (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1}),
            (STAGE_TYPE_SWISS, {"swiss_rounds": 2}),
            (STAGE_TYPE_SINGLE_ELIM, {"se_bracket_size": 4, "third_place_match": False}),
        ],
    )
    def test_the_preview_lists_the_matches_that_get_created(
        self, host_client, make_stage, stage_type, config
    ):
        stage = make_stage(stage_type, **config)
        body = host_client.get(_url(stage)).content.decode()
        assert 'id="fixture-preview"' in body
        host_client.post(_url(stage), {"fingerprint": _fp(stage)})
        # Later Swiss rounds planned ahead (#378) are not part of the round-1 preview.
        generated = Match.objects.filter(stage=stage).exclude(
            stage_round__isnull=False, stage_round__paired_at__isnull=True
        )
        for match in generated:
            assert match.code in body
            assert match.home_label in body

    def test_a_bracket_preview_names_unresolved_slots_readably(self, host_client, make_stage):
        stage = make_stage(STAGE_TYPE_SINGLE_ELIM, se_bracket_size=4, third_place_match=True)
        body = host_client.get(_url(stage)).content.decode()
        assert "Winner SF1" in body and "Loser SF1" in body
        assert "Winner of " not in body

    def test_the_form_carries_the_fingerprint(self, host_client, make_stage):
        stage = make_stage(rr_legs=1)
        resp = host_client.get(_url(stage))
        assert f'value="{resp.context["plan"].fingerprint}"' in resp.content.decode()

    def test_a_stale_fingerprint_rerenders_and_writes_nothing(self, host_client, make_stage):
        stage = make_stage(rr_legs=1)
        fingerprint = host_client.get(_url(stage)).context["plan"].fingerprint
        entry = stage.entries.first()
        entry.seed = 7
        entry.save(update_fields=["seed"])
        resp = host_client.post(_url(stage), {"fingerprint": fingerprint})
        assert resp.status_code == 200
        assert "changed since this preview" in resp.context["error_message"]
        assert resp.context["plan"].fingerprint != fingerprint
        assert not Match.objects.filter(stage=stage).exists()
        assert not stage.entries.filter(frozen_at__isnull=False).exists()

    def test_a_matching_fingerprint_commits(self, host_client, make_stage):
        stage = make_stage(rr_legs=1)
        fingerprint = host_client.get(_url(stage)).context["plan"].fingerprint
        host_client.post(_url(stage), {"fingerprint": fingerprint})
        assert Match.objects.filter(stage=stage).count() == 6


class TestFingerprintIsRequired:
    """A confirm POST without the preview's fingerprint is as outdated as a stale one."""

    @pytest.mark.parametrize("data", [{}, {"fingerprint": ""}])
    @pytest.mark.parametrize(
        ("stage_type", "config"),
        [
            (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1}),
            (STAGE_TYPE_SWISS, {"swiss_rounds": 2}),
            (STAGE_TYPE_SINGLE_ELIM, {"se_bracket_size": 4, "third_place_match": False}),
        ],
    )
    def test_a_post_without_a_fingerprint_writes_nothing(
        self, host_client, make_stage, stage_type, config, data
    ):
        stage = make_stage(stage_type, **config)
        resp = host_client.post(_url(stage), data)
        assert resp.status_code == 200
        assert "preview is outdated, please review again" in resp.context["error_message"]
        assert not Match.objects.filter(stage=stage).exists()
        assert not stage.entries.filter(frozen_at__isnull=False).exists()
        # The page it re-renders carries the current fingerprint to confirm.
        assert resp.context["plan"].fingerprint in resp.content.decode()

    def test_a_stale_fingerprint_says_the_same(self, host_client, make_stage):
        stage = make_stage(rr_legs=1)
        resp = host_client.post(_url(stage), {"fingerprint": "0" * 24})
        assert "preview is outdated, please review again" in resp.context["error_message"]
        assert not Match.objects.filter(stage=stage).exists()

    def test_the_current_fingerprint_commits(self, host_client, make_stage):
        stage = make_stage(rr_legs=1)
        host_client.post(_url(stage), {"fingerprint": _fp(stage)})
        assert Match.objects.filter(stage=stage).exists()
