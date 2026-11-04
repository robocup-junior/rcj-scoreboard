import logging
from urllib.parse import quote

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, StageEntry, StageRound
from core.tests.factories import (
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer.fixtures import FixtureGenerationError, plan_fixtures
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, Match, SoccerStageConfig
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.views.swiss import build_next_round_plan
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture
def swiss(league):
    """``swiss(n)`` -> (stage, teams): a Swiss stage with no rounds, teams named T0..Tn-1."""

    def make(n=4, rounds=3, names=None):
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=rounds)
        teams = [TeamFactory(league=league, name=name) for name in names or _names(n)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        return stage, teams

    return make


def _names(n):
    return [f"T{i}" for i in range(n)]


def play_round(stage, index, pairs=(), byes=(), completed=True):
    """Round ``index``: each (home, away) pair won 1-0 by home, plus completed byes."""
    stage_round = StageRoundFactory(stage=stage, index=index)
    result = {}
    if completed:
        result = {"home_goals": 1, "away_goals": 0, "reported_at": timezone.now()}
    for home, away in pairs:
        MatchFactory(
            stage=stage,
            stage_round=stage_round,
            home_team=home,
            away_team=away,
            status=Match.Status.COMPLETED if completed else Match.Status.SCHEDULED,
            reported_by=UserFactory() if completed else None,
            **result,
        )
    for team in byes:
        MatchFactory(
            stage=stage,
            stage_round=stage_round,
            home_team=team,
            away_team=None,
            is_bye=True,
            status=Match.Status.COMPLETED,
            home_goals=10,
            away_goals=0,
        )


def play_round_1(stage, teams):
    pairs = list(zip(teams[::2], teams[1::2], strict=False))
    play_round(stage, 1, pairs, byes=teams[-1:] if len(teams) % 2 else ())


def _url(stage, name="tournament:stage_next_round_confirm"):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _post(client, stage, fingerprint=None):
    if fingerprint is None:
        try:
            fingerprint = plan_fixtures(stage).fingerprint()
        except FixtureGenerationError:
            fingerprint = "x"  # the generator refuses before the preview matters
    return client.post(_url(stage, "tournament:stage_next_round"), {"fingerprint": fingerprint})


def _row(plan, label):
    for p in plan.preconditions:
        if p.label == label:
            return p
    raise AssertionError(f"No precondition {label!r} in {[p.label for p in plan.preconditions]}")


@pytest.fixture
def ready(swiss):
    """Four teams, round 1 complete: every precondition for round 2 passes."""
    stage, teams = swiss()
    play_round_1(stage, teams)
    return stage, teams


class TestConfirmPage:
    def test_ready_stage_summary_and_enabled_submit(self, host_client, ready):
        stage, _teams = ready
        resp = host_client.get(_url(stage))
        plan = resp.context["plan"]
        assert (plan.current_round_index, plan.target_round_index) == (1, 2)
        assert (plan.active_entry_count, plan.predicted_match_count) == (4, 2)
        assert plan.can_run
        assert plan.bye_recipient_name is None
        body = resp.content.decode()
        assert "Current round</dt><dd>1 of 3<" in body
        assert "Target round</dt><dd>2<" in body
        assert "Generate round 2" in body
        assert "Top of standings" in body
        assert "auto-bye" not in body.lower()
        assert "disabled" not in body

    def test_fresh_stage_targets_round_1_and_hides_zero_point_standings(self, host_client, swiss):
        stage, _teams = swiss(3)
        resp = host_client.get(_url(stage))
        plan = resp.context["plan"]
        assert (plan.current_round_index, plan.target_round_index) == (0, 1)
        assert len(plan.top_standings) == 3
        assert all(row.points == 0 for row in plan.top_standings)
        assert "Top of standings" not in resp.content.decode()

    def test_odd_n_names_lowest_ranked_bye_recipient(self, host_client, swiss):
        stage, _teams = swiss(names=["Falcons", "Robotron", "Hexanauts", "Quanta", "Zelos"])
        resp = host_client.get(_url(stage))
        plan = resp.context["plan"]
        assert plan.predicted_match_count == 3
        assert plan.bye_recipient_name == "Zelos"
        body = resp.content.decode().lower()
        assert "zelos" in body
        assert "auto-bye" in body
        assert "auto-completed" in body

    def test_bye_skips_team_with_prior_bye(self, swiss):
        stage, (a, b, c) = swiss(names=["A", "B", "C"], rounds=4)
        play_round(stage, 1, [(a, b)], byes=[c])
        assert build_next_round_plan(stage).bye_recipient_name in ("A", "B")

    def test_withdrawn_team_left_out_of_standings_preview(self, host_client, swiss):
        stage, (winner, *others) = swiss(names=["A_winner", "B_active", "C_active", "D_active"])
        play_round(stage, 1, [(winner, others[0]), (others[1], others[2])])
        with unlogged_writes("test data: a withdrawn team"):
            stage.entries.filter(team=winner).update(status=StageEntry.Status.WITHDRAWN)
        resp = host_client.get(_url(stage))
        names = [row.team_name for row in resp.context["plan"].top_standings]
        assert set(names) <= {"B_active", "C_active", "D_active"}
        body = resp.content.decode()
        start = body.find('<div class="panel-title">Top of standings</div>')
        assert start != -1
        assert "A_winner" not in body[start : body.find("</ol>", start)]


class TestPreconditions:
    def test_previous_round_incomplete(self, swiss):
        stage, teams = swiss()
        play_round(stage, 1, [teams[:2]], completed=False)
        row = _row(build_next_round_plan(stage), "Previous round complete")
        assert row.status == "fail"
        assert "Round 1 has 1 scheduled match outstanding" in row.detail

    def test_empty_previous_round(self, swiss):
        stage, _teams = swiss()
        StageRoundFactory(stage=stage, index=1)
        row = _row(build_next_round_plan(stage), "Previous round complete")
        assert row.status == "fail"
        assert "no matches" in row.detail
        assert "hand-created" in row.detail

    def test_every_team_already_had_a_bye(self, swiss):
        stage, teams = swiss(3, rounds=10)
        for index, team in enumerate(teams, start=1):
            others = [other for other in teams if other is not team]
            play_round(stage, index, [others], byes=[team])
        plan = build_next_round_plan(stage)
        assert _row(plan, "Bye candidate available").status == "fail"
        assert not plan.can_run


def _drop_config(stage, teams):
    SoccerStageConfig.objects.filter(stage=stage).delete()


def _leave_one_team(stage, teams):
    with unlogged_writes("test data: withdrawn teams"):
        stage.entries.exclude(team=teams[0]).update(status=StageEntry.Status.WITHDRAWN)


def _leave_round_1_open(stage, teams):
    play_round(stage, 1, [teams[:2]], completed=False)


def _play_every_round(stage, teams):
    for index in (1, 2, 3):
        play_round(stage, index, [teams[:2], teams[2:]])


def _play_two_of_two_rounds(stage, teams):
    with unlogged_writes("test data: a two-round Swiss stage"):
        SoccerStageConfig.objects.filter(stage=stage).update(swiss_rounds=2)
    for index in (1, 2):
        play_round(stage, index, [teams[:2], teams[2:]])


def _hand_create_round(stage, teams):
    StageRoundFactory(stage=stage, index=1)


class TestFixLinks:
    @pytest.mark.parametrize(
        ("tweak", "label", "url_name", "loops_back"),
        [
            (_drop_config, "Number of Swiss rounds", "tournament:stage_edit", True),
            (_leave_one_team, "At least 2 active entries", "tournament:entry_list", False),
            (None, "Round 1 has been generated", "tournament:stage_generate_fixtures_confirm",
             False),
            (_leave_round_1_open, "Previous round complete", "soccer:stage_progress", False),
            # At max_rounds_for(4) == 3 the stage form rejects any higher swiss_rounds,
            # so no link; below the cap, raising swiss_rounds is the fix.
            (_play_every_round, "Within max rounds", None, False),
            (_play_two_of_two_rounds, "Within max rounds", "tournament:stage_edit", True),
        ],
    )  # fmt: skip
    def test_failing_row_links_to_its_fix(self, swiss, tweak, label, url_name, loops_back):
        stage, teams = swiss()
        if tweak:
            tweak(stage, teams)
        row = _row(build_next_round_plan(Stage.objects.get(pk=stage.pk)), label)
        assert row.status == "fail"
        if url_name is None:
            assert row.fix_url is None
            return
        assert row.fix_url.startswith(_url(stage, url_name))
        assert row.fix_label
        back = f"next={quote(_url(stage), safe='')}"
        assert (back in row.fix_url) is loops_back

    def test_bye_exhaustion_links_to_entries(self, swiss):
        stage, teams = swiss(3, rounds=10)
        for index, team in enumerate(teams, start=1):
            play_round(stage, index, [[other for other in teams if other is not team]], [team])
        row = _row(build_next_round_plan(stage), "Bye candidate available")
        assert row.fix_url == _url(stage, "tournament:entry_list")

    def test_rows_without_a_host_fix_carry_no_link(self, league, swiss):
        stage, teams = swiss()
        _hand_create_round(stage, teams)
        assert _row(build_next_round_plan(stage), "Previous round complete").fix_url is None
        rr = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        assert _row(build_next_round_plan(rr), "Stage is Swiss").fix_url is None

    def test_confirm_page_renders_the_link(self, host_client, swiss):
        stage, _teams = swiss()
        body = host_client.get(_url(stage)).content.decode()
        assert f'href="{_url(stage, "tournament:stage_generate_fixtures_confirm")}"' in body


class TestPost:
    def test_creates_next_round_and_links_autoplace(self, host_client, ready):
        stage, _teams = ready
        resp = _post(host_client, stage)
        assert resp["Location"] == _url(stage, "soccer:stage_progress")
        round_2 = StageRound.objects.get(stage=stage, index=2)
        assert round_2.matches.filter(is_bye=False).count() == 2
        assert not round_2.matches.filter(is_bye=True).exists()
        [flash] = [str(m) for m in get_messages(resp.wsgi_request)]
        assert "Generated round 2 with 2 matches." in flash
        assert f'<a href="{_url(stage, "tournament:stage_autoplace_confirm")}">' in flash
        assert "Schedule these matches." in flash

    def test_odd_n_creates_bye(self, host_client, swiss):
        stage, teams = swiss(3, rounds=4)
        play_round(stage, 1, [teams[1:]], byes=teams[:1])
        resp = _post(host_client, stage)
        assert resp.status_code == 302
        round_2 = StageRound.objects.get(stage=stage, index=2)
        assert round_2.matches.filter(is_bye=True).count() == 1
        assert round_2.matches.filter(is_bye=False).count() == 1
        [flash] = [str(m) for m in get_messages(resp.wsgi_request)]
        assert "Generated round 2 with 1 match and 1 bye." in flash


class TestPostRefusesFailingPreconditions:
    def test_no_round_1(self, host_client, swiss):
        stage, _teams = swiss()
        resp = _post(host_client, stage)
        assert resp.status_code == 200
        assert _row(resp.context["plan"], "Round 1 has been generated").status == "fail"
        assert b"Submission blocked" in resp.content
        assert b"disabled" in resp.content
        assert not StageRound.objects.filter(stage=stage).exists()

    def test_previous_round_incomplete(self, host_client, swiss):
        stage, teams = swiss()
        play_round(stage, 1, [teams[:2]], completed=False)
        resp = _post(host_client, stage)
        assert resp.status_code == 200
        assert "Round 1 has 1 scheduled match" in resp.content.decode()
        assert not StageRound.objects.filter(stage=stage, index=2).exists()

    def test_max_rounds_reached(self, host_client, ready):
        stage, teams = ready
        for index in (2, 3):
            play_round(stage, index, [teams[:2], teams[2:]])
        resp = _post(host_client, stage)
        assert resp.status_code == 200
        fails = [p.label for p in resp.context["plan"].preconditions if p.status == "fail"]
        assert fails == ["Within max rounds"]
        body = resp.content.decode()
        assert "already played the most Swiss rounds its current 4 teams allow (3)." in body
        assert _url(stage, "tournament:stage_edit") not in body
        assert not StageRound.objects.filter(stage=stage, index=4).exists()


class TestPostGeneratorErrors:
    def _boom(self, monkeypatch, exc):
        def boom(stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None):
            raise exc

        monkeypatch.setattr("soccer.views.swiss.generate_swiss_round", boom)

    @pytest.mark.parametrize(
        "exc,logged",
        [
            (FixtureGenerationError("domain-rejection"), False),
            (ValidationError("unexpected-from-match-save"), True),
        ],
    )
    def test_validation_errors_render_inline(
        self, host_client, ready, monkeypatch, caplog, exc, logged
    ):
        stage, _teams = ready
        self._boom(monkeypatch, exc)
        with caplog.at_level(logging.ERROR):
            resp = _post(host_client, stage)
        assert resp.status_code == 200
        assert exc.messages[0] in resp.content.decode()
        assert "plan" in resp.context
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("Unexpected ValidationError" in m for m in errors) is logged

    def test_integrity_error_is_logged_and_hidden(self, host_client, ready, monkeypatch, caplog):
        stage, _teams = ready
        self._boom(monkeypatch, IntegrityError("UNIQUE constraint failed: secret-schema-detail"))
        with caplog.at_level(logging.ERROR):
            resp = _post(host_client, stage)
        body = resp.content.decode()
        assert resp.status_code == 200
        assert "database integrity error" in body
        assert "contact an operator" in body
        assert "secret-schema-detail" not in body
        assert any(
            "IntegrityError" in r.getMessage() and "secret-schema-detail" in r.getMessage()
            for r in caplog.records
        )
        assert not StageRound.objects.filter(stage=stage, index=2).exists()


class TestRoundPreview:
    @pytest.fixture
    def preview(self, host_client, swiss):
        stage, teams = swiss(4)
        play_round(stage, 1, pairs=[(teams[0], teams[1]), (teams[2], teams[3])])
        return stage, teams, host_client.get(_url(stage))

    def test_lists_the_real_pairings_and_no_rematch(self, preview):
        _stage, teams, resp = preview
        body = resp.content.decode()
        assert 'id="fixture-preview"' in body
        assert "Round 2" in body
        proposal = resp.context["plan"].preview.proposal
        pairs = {
            frozenset({proposal.team_at(m.home_seat).pk, proposal.team_at(m.away_seat).pk})
            for m in proposal.matches
        }
        assert pairs == {
            frozenset({teams[0].pk, teams[2].pk}),
            frozenset({teams[1].pk, teams[3].pk}),
        }

    def test_stale_fingerprint_writes_nothing(self, host_client, preview):
        stage, teams, resp = preview
        fingerprint = resp.context["plan"].fingerprint
        entry = stage.entries.get(team=teams[0])
        entry.status = StageEntry.Status.WITHDRAWN
        entry.save(update_fields=["status"])
        url = _url(stage, "tournament:stage_next_round")
        again = host_client.post(url, {"fingerprint": fingerprint})
        assert again.status_code == 200
        assert "changed since this preview" in again.context["error_message"]
        assert not StageRound.objects.filter(stage=stage, index=2).exists()


class TestFingerprintIsRequired:
    @pytest.mark.parametrize("fingerprint", ["", "0" * 24])
    def test_a_missing_or_stale_fingerprint_writes_nothing(self, host_client, ready, fingerprint):
        stage, _teams = ready
        resp = host_client.post(
            _url(stage, "tournament:stage_next_round"), {"fingerprint": fingerprint}
        )
        assert resp.status_code == 200
        assert "preview is outdated, please review again" in resp.context["error_message"]
        assert not StageRound.objects.filter(stage=stage, index=2, paired_at__isnull=False).exists()

    def test_a_post_with_no_fingerprint_field_at_all_is_refused(self, host_client, ready):
        stage, _teams = ready
        resp = host_client.post(_url(stage, "tournament:stage_next_round"))
        assert "preview is outdated, please review again" in resp.context["error_message"]
        assert not StageRound.objects.filter(stage=stage, index=2, paired_at__isnull=False).exists()
