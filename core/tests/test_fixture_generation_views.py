from urllib.parse import quote

import pytest
from django.urls import reverse

from core.models import StageEntry, StageRound
from core.stage_summary import fixture_summaries
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import (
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


_EDIT = "tournament:stage_edit"
_ENTRIES = "tournament:entry_list"


def _failing(stage, label, url_name, loops_back):
    """The plan's failing row ``label`` and its link to the fix (only the stage edit form honours
    ``next``, so only its link round-trips here)."""
    plan = build_plan(stage)
    [row] = [p for p in plan.preconditions if p.label == label]
    assert row.status == "fail", label
    assert not plan.can_run, label
    assert row.fix_url.startswith(_url(stage, url_name)), label
    assert row.fix_label, label
    assert (f"next={quote(_url(stage), safe='')}" in row.fix_url) is loops_back, label
    return row


def _generated(stage, matches, rounds):
    """The plan predicted ``matches`` and ``rounds`` and the generator makes just that."""
    plan = build_plan(stage)
    assert plan.can_run
    assert (plan.predicted_match_count, plan.predicted_round_count) == (matches, rounds)
    assert all(p.fix_url is None for p in plan.preconditions if p.status != "fail")
    generate_single_elim(
        stage
    ) if stage.stage_type == STAGE_TYPE_SINGLE_ELIM else generate_round_robin(stage)
    assert Match.objects.filter(stage=stage).count() == matches
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        # The league page counts the generated bracket the same way.
        assert fixture_summaries([stage])[stage.pk].round_count == rounds


class TestPlans:
    def test_round_robin(self, make_stage):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        _generated(make_stage(n=4, rr_legs=2), 12, 6)
        _failing(make_stage(n=2), "Round-robin format", _EDIT, True)
        plan = build_plan(make_stage(groups=[1, 1, 2], rr_legs=1))
        assert _statuses(plan)["Group 2"] == "warn", "a solo group warns"
        assert plan.can_run
        assert (plan.predicted_match_count, plan.predicted_round_count) == (1, None)
        stage = make_stage(groups=[1, 1, 1], rr_legs=1)
        for _ in range(2):
            StageEntryFactory(stage=stage, group=2, status=StageEntry.Status.WITHDRAWN)
        _failing(stage, "Group 2", _ENTRIES, False)  # an all-withdrawn group
        stage = make_stage(n=0, rr_legs=1)
        _failing(stage, "At least one active entry", _ENTRIES, False)
        stage.stage_type = "mystery_format"
        plan = build_plan(stage)
        assert [(p.label, p.status) for p in plan.preconditions] == [
            ("Supported stage type", "fail")
        ]
        assert not plan.can_run and plan.preconditions[0].fix_url is None
        # No group has two playing entries.
        plan = build_plan(make_stage(groups=[1, 2], rr_legs=1))
        assert _statuses(plan)["At least 2 active teams in a group"] == "fail"
        assert plan.predicted_match_count == 0
        assert not plan.can_run
        stage = make_stage(n=2, rr_legs=1)
        MatchFactory(stage=stage)
        _failing(stage, "No existing matches", "tournament:stage_unfreeze", False)

    def test_single_elim_page_playoff_and_final_third(self, make_stage):
        # The third-place match shares the final's round, as on the league page.
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        _generated(
            make_stage(STAGE_TYPE_SINGLE_ELIM, n=4, se_bracket_size=4, third_place_match=True),
            4,
            2,
        )
        # Undersized: early rounds collapse, so log2(bracket) would overcount.
        _generated(
            make_stage(STAGE_TYPE_SINGLE_ELIM, n=5, se_bracket_size=8, third_place_match=False),
            4,
            3,
        )
        stage = make_stage(
            STAGE_TYPE_SINGLE_ELIM, n=3, se_bracket_size=3, knockout_format="page_playoff"
        )
        _generated(stage, 2, 2)
        size = next(c for c in build_plan(stage).preconditions if c.label == "Bracket size")
        assert size.detail == "Page playoff (3 teams)"
        _generated(
            make_stage(
                STAGE_TYPE_SINGLE_ELIM,
                n=4,
                se_bracket_size=4,
                knockout_format="final_third",
                third_place_match=True,
            ),
            2,
            1,
        )
        for n in (0, 5):
            _failing(
                make_stage(STAGE_TYPE_SINGLE_ELIM, n=n, se_bracket_size=4),
                "Active entries within bracket",
                _ENTRIES,
                False,
            )
        stage = make_stage(STAGE_TYPE_SINGLE_ELIM, n=2)
        _failing(stage, "Bracket size", _EDIT, True)
        assert _statuses(build_plan(stage)) == {"Bracket size": "fail", "No existing matches": "ok"}
        for knockout_format, bracket, n, message in (
            ("page_playoff", 3, 2, "at least 3 teams"),
            ("final_third", 4, 3, "exactly 4 teams"),
        ):
            stage = make_stage(
                STAGE_TYPE_SINGLE_ELIM,
                n=n,
                se_bracket_size=bracket,
                knockout_format=knockout_format,
            )
            row = _failing(stage, "Active entries within bracket", _ENTRIES, False)
            assert message in row.detail

    @pytest.mark.sweep
    def test_swiss(self, make_stage):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        plan = build_plan(make_stage(STAGE_TYPE_SWISS, swiss_rounds=3))
        assert (plan.predicted_match_count, plan.predicted_round_count) == (2, 1)
        assert plan.can_run
        assert all(p.status == "ok" and p.fix_url is None for p in plan.preconditions)
        stage = make_stage(STAGE_TYPE_SWISS, n=5, swiss_rounds=3)
        plan = build_plan(stage)
        assert plan.predicted_match_count == 3
        assert plan.can_run
        assert "bye" in next(p for p in plan.preconditions if p.status == "warn").detail
        stage_round = generate_swiss_round(stage)
        assert Match.objects.filter(stage=stage, is_bye=True).count() == 1
        # The stashed count is captured in-transaction, so a racing unfreeze can't lower it.
        Match.objects.filter(stage=stage).delete()
        assert generated_match_count(stage_round) == 3
        _failing(
            make_stage(STAGE_TYPE_SWISS, n=1, swiss_rounds=3),
            "At least 2 active teams",
            _ENTRIES,
            False,
        )
        _failing(make_stage(STAGE_TYPE_SWISS, n=2), "Number of Swiss rounds", _EDIT, True)


class TestPost:
    @pytest.mark.parametrize(
        "stage_type,config,expected",
        [
            (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1}, 6),
            pytest.param(STAGE_TYPE_SWISS, {"swiss_rounds": 3}, 2, marks=pytest.mark.sweep),
            (STAGE_TYPE_SINGLE_ELIM, {"se_bracket_size": 4, "third_place_match": True}, 4),
        ],
    )
    def test_the_preview_lists_what_confirming_generates_freezes_and_links_autoplace(
        self, host_client, make_stage, stage_type, config, expected
    ):
        """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
        stage = make_stage(stage_type, **config)
        resp = host_client.get(_url(stage))
        body = resp.content.decode()
        assert 'id="fixture-preview"' in body
        if stage_type == STAGE_TYPE_ROUND_ROBIN:
            plan = resp.context["plan"]
            assert plan.stage_type_display == "Round Robin"
            assert (plan.active_entry_count, plan.predicted_match_count) == (4, 6)
            assert "This locks the list of teams." in body
            assert "6 · 3 rounds" in body
            assert "Generator" not in body and "Predicted" not in body
        if stage_type == STAGE_TYPE_SINGLE_ELIM:
            assert "Winner SF1" in body and "Loser SF1" in body
            assert "Winner of " not in body
        resp = host_client.post(_url(stage), {"fingerprint": _fp(stage)}, follow=True)
        fixtures_url = _url(stage, "tournament:entry_list") + "#fixtures"
        assert resp.redirect_chain[-1][0] == fixtures_url
        # A Swiss stage also gets its later rounds as pairing-pending rows (2 per round).
        planned_ahead = 4 if stage_type == STAGE_TYPE_SWISS else 0
        assert Match.objects.filter(stage=stage).count() == expected + planned_ahead
        assert not stage.entries.filter(
            status=StageEntry.Status.ACTIVE, frozen_at__isnull=True
        ).exists()
        # The preview listed the matches that got created (not Swiss rounds planned ahead, #378).
        listed = Match.objects.filter(stage=stage).exclude(
            stage_round__isnull=False, stage_round__paired_at__isnull=True
        )
        for match in listed if stage_type != STAGE_TYPE_ROUND_ROBIN else []:
            assert match.code in body
            assert match.home_label in body
        [message] = [str(m) for m in resp.context["messages"]]
        assert f"Generated {expected} matches." in message
        assert f'<a href="{_url(stage, "tournament:stage_autoplace_confirm")}">' in message
        assert "Schedule these matches." in message
        assert f'<a href="{fixtures_url}">View fixtures</a>' in message
        if stage_type == STAGE_TYPE_SWISS:
            assert StageRound.objects.filter(stage=stage, index=1).exists()

    @pytest.mark.sweep
    def test_a_post_without_the_previews_current_fingerprint_writes_nothing(
        self, host_client, make_stage
    ):
        """A confirm POST without the preview's fingerprint is as outdated as a stale one, and a
        failed precondition is shown before the fingerprint is looked at."""
        outdated = "preview is outdated, please review again"
        stage = make_stage(n=2, rr_legs=1)
        resp = host_client.post(_url(stage), {})
        assert resp.status_code == 200
        assert outdated in resp.context["error_message"]
        # The page it re-renders carries the current fingerprint to confirm.
        assert resp.context["plan"].fingerprint in resp.content.decode()
        resp = host_client.post(_url(stage), {"fingerprint": "0" * 24})
        assert outdated in resp.context["error_message"]
        fingerprint = resp.context["plan"].fingerprint
        entry = stage.entries.first()
        entry.seed = 7
        entry.save(update_fields=["seed"])
        resp = host_client.post(_url(stage), {"fingerprint": fingerprint})
        assert resp.status_code == 200
        assert "changed since this preview" in resp.context["error_message"]
        assert resp.context["plan"].fingerprint != fingerprint
        assert not Match.objects.filter(stage=stage).exists()
        assert not stage.entries.filter(frozen_at__isnull=False).exists()
        resp = host_client.post(_url(stage), {"fingerprint": _fp(stage)}, follow=True)
        assert resp.redirect_chain[-1][0] == _url(stage, "tournament:entry_list") + "#fixtures"
        assert Match.objects.filter(stage=stage).count() == 1, "two entries are enough"
        solo = make_stage(n=1, rr_legs=1)
        resp = host_client.post(_url(solo), {"fingerprint": "x"})
        assert resp.status_code == 200
        assert "at least 2 active teams" in resp.context["error_message"]
        assert b"Generation failed." in resp.content
        assert not Match.objects.filter(stage=solo).exists()
        assert not solo.entries.filter(frozen_at__isnull=False).exists()
