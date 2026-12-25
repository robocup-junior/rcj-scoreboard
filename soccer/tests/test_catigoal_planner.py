"""Pure CatiGoal planning over the fixture feeds, and the preview presenter."""

import dataclasses
import datetime

import pytest

from soccer.catigoal.plan import Action, ImportParams, Plan
from soccer.catigoal.planner import build_plan, plan_matches, plan_stages
from soccer.catigoal.presenter import _utc_offset_label, plan_to_context
from soccer.catigoal.snapshot import ExistingSnapshot
from soccer.catigoal.stages import SINGLE_ELIM
from soccer.tests.catigoal_fixtures import feed as trimmed_feed
from soccer.tests.catigoal_fixtures import load_payload


def feed(slug, **edits):
    """The whole feed: planning is pure and fast, and these tests count what the full feeds hold."""
    return trimmed_feed(slug, full=True, **edits)


def _plan(slug, **params):
    return build_plan(feed(slug), ImportParams(region_slug="x", **params), ExistingSnapshot())


def _kinds(plan):
    return {w.kind for w in plan.warnings}


def _matches(fixture, **params):
    """``(matches, warnings)`` of a feed."""
    plan = Plan(stages=plan_stages(fixture))
    plan_matches(plan, fixture, ImportParams(region_slug="x", **params))
    return plan.matches, plan.warnings


class TestStages:
    @pytest.mark.sweep
    def test_swiss_rounds_collapse_into_one_stage(self):
        stages = plan_stages(feed("RCJI25"))
        [swiss] = [s for s in stages if (s.league_abbrev, s.stage_type) == ("OPEN", "swiss")]
        assert swiss.swiss_rounds == 7
        assert swiss.stage_round_indexes == [1, 2, 3, 4, 5, 6, 7]
        assert {"SwissR1", "SwissR7"} <= set(swiss.source_stages)

    @pytest.mark.sweep
    def test_bare_swiss_stage_becomes_a_one_round_shell(self):
        def collapse_leagues(payload):
            for league in payload["leagues"]:
                stages = league["league_stages"]
                if stages[0]["name"] == "SwissR1":
                    league["league_stages"] = [{**stages[0], "name": "Swiss"}, *stages[7:]]

        def collapse_matches(payload):
            for row in payload["matches"]:
                if row["league_stage"].startswith("SwissR"):
                    row["league_stage"] = "Swiss"

        fixture = feed("RCJI25", edit_leagues=collapse_leagues, edit_matches=collapse_matches)
        stages = plan_stages(fixture)
        swiss = [s for s in stages if s.stage_type == "swiss"]
        assert {s.league_abbrev for s in swiss} == {"OPEN", "LW"}
        for s in swiss:
            assert (s.swiss_rounds, s.stage_round_indexes, s.source_stages) == (1, [1], ["Swiss"])
        matches, _ = _matches(fixture)
        in_swiss = [m for m in matches if m.stage_key in {s.key for s in swiss}]
        assert in_swiss and {m.stage_round_index for m in in_swiss} == {1}

    @pytest.mark.sweep
    def test_numbered_group_phases_collapse_into_one_round_robin(self):
        stages = plan_stages(feed("RCJE2025"))
        assert any(
            s.stage_type == "round_robin" and len(s.stage_round_indexes) == 6 for s in stages
        )


class TestMatches:
    @pytest.mark.sweep
    def test_two_team_match_is_a_scheduled_fixture_with_referees(self):
        matches, _ = _matches(feed("RCJI25"))
        first = {(m.league_abbrev, m.sequence): m for m in matches}[("OPEN", 1)]
        assert first.status == "scheduled"
        assert (first.home_goals, first.away_goals) == (None, None)
        assert first.home_team_cid and first.away_team_cid
        assert first.stage_round_index == 1
        assert first.referees == (("Referee", "062"), ("Referee", "057"), ("Referee", "059"))

    @pytest.mark.sweep
    def test_bye_is_a_canonical_win_and_placeholders_are_dropped(self):
        matches, warnings = _matches(feed("RCJI25"), points_win=3)
        bye = next(m for m in matches if m.is_bye)
        assert (bye.status, bye.away_team_cid) == ("completed", None)
        assert (bye.home_goals, bye.away_goals, bye.home_points, bye.away_points) == (10, 0, 3, 0)
        dropped = " ".join(w.message for w in warnings if w.kind == "placeholder_dropped")
        assert all(f"Match {number} " in dropped for number in (154, 166, 178))
        assert all(m.home_team_cid or m.away_team_cid for m in matches)
        stage_keys = {s.key for s in plan_stages(feed("RCJI25"))}
        assert all(m.stage_key in stage_keys for m in matches)

    @pytest.mark.sweep
    @pytest.mark.parametrize("import_scores", [False, True])
    def test_scores_import_only_when_opted_in(self, import_scores):
        matches, warnings = _matches(feed("RCJE26"), import_scores=import_scores)
        played = [m for m in matches if not m.is_bye]
        already_scored = [w for w in warnings if w.kind == "already_scored"]
        if not import_scores:
            assert all(m.status == "scheduled" for m in played)
            assert already_scored
            return
        assert not already_scored
        scored = [m for m in played if m.status == "completed"]
        assert scored
        for m in scored:  # points come from the host scheme, not the feed
            expected = (3, 0) if m.home_goals > m.away_goals else (0, 3)
            if m.home_goals == m.away_goals:
                expected = (1, 1)
            assert (m.home_points, m.away_points) == expected

    def test_the_sets_of_a_finals_stage_are_the_final_and_the_third_place_match(self):
        matches, _ = _matches(feed("RCJE26"))
        labels = {m.sequence: m.round_label for m in matches if m.round_label}
        assert labels == {
            **dict.fromkeys((181, 230, 296, 264), "F"),
            **dict.fromkeys((182, 231, 297, 265), "3RD"),
        }
        # Two sets of one pair are games of one final.
        fixture = feed("RCJE26")
        final = next(m for m in fixture.matches if m.number == 181)
        rows = [
            dataclasses.replace(m, team1_id=final.team1_id, team2_id=final.team2_id)
            if m.number == 182
            else m
            for m in fixture.matches
        ]
        matches, _ = _matches(dataclasses.replace(fixture, matches=rows))
        assert {m.round_label for m in matches if m.sequence in (181, 182)} == {""}

    def test_a_knockout_match_with_one_known_team_is_a_fixture_not_a_bye(self):
        fixture = feed("RCJE26")
        rows = [
            dataclasses.replace(m, team2_id=None, goals1=None, goals2=None)
            if m.number == 181
            else m
            for m in fixture.matches
        ]
        matches, _ = _matches(dataclasses.replace(fixture, matches=rows))
        final = next(m for m in matches if m.sequence == 181)
        assert (final.is_bye, final.status, final.round_label) == (False, "scheduled", "F")
        assert final.home_team_cid and final.away_team_cid is None

    def test_tied_knockout_stays_a_fixture(self):
        fixture = feed("RCJE26")
        stages = plan_stages(fixture)
        knockout = next(s for s in stages if s.stage_type == SINGLE_ELIM).source_stages[0]
        target = next(
            m
            for m in fixture.matches
            if m.league_stage == knockout and m.team2_id and m.goals1 is not None
        )
        tied = [
            dataclasses.replace(m, goals1=2, goals2=2) if m is target else m
            for m in fixture.matches
        ]
        matches, warnings = _matches(dataclasses.replace(fixture, matches=tied), import_scores=True)
        assert next(m for m in matches if m.sequence == target.number).status == "scheduled"
        assert any(w.kind == "score_not_imported" for w in warnings)


class TestBuildPlan:
    @pytest.mark.sweep
    def test_full_graph(self):
        plan = _plan("RCJE26")
        summary = plan.summary()
        assert plan.tournament.action == Action.CREATE
        created = {k: summary[k]["create"] for k in ("leagues", "stages", "teams", "matches")}
        assert created == {"leagues": 4, "stages": 12, "teams": 37, "matches": 140}
        assert plan.stage_entries
        assert isinstance(plan.tournament_start_date, datetime.date)
        assert plan.tournament_start_date <= plan.tournament_end_date
        assert "already_scored" in _kinds(plan)
        assert all(m.status == "scheduled" or m.is_bye for m in plan.matches)

    @pytest.mark.sweep
    def test_only_competitive_leagues_and_their_teams(self):
        plan = _plan("RCJI25", default_country="BR")
        abbrevs = {lg.abbrev for lg in plan.leagues}
        assert len(abbrevs) == 4 and plan.summary()["teams"]["create"] == 54
        assert not abbrevs & {"OSSL", "LWSSL", "IntO", "IntLW"}
        assert all(t.league_abbrev in abbrevs for t in plan.teams)
        assert sorted(lg.order for lg in plan.leagues) == [1, 2, 3, 4]
        assert {"country_unresolved", "placeholder_dropped"} <= _kinds(plan)

    @pytest.mark.sweep
    def test_unchanged_matches_skip_on_reimport(self):
        snapshot = ExistingSnapshot(tournament=object())
        snapshot.match_lastpub_by_seq = {
            m["number"]: m["last_published"] for m in load_payload("RCJE26", "matches")["matches"]
        }
        plan = build_plan(feed("RCJE26"), ImportParams(region_slug="x"), snapshot)
        assert plan.summary()["matches"] == {"create": 0, "update": 0, "skip": 140}

    @pytest.mark.parametrize(
        "slug, timezone, warning",
        [
            ("RCJE26", "Europe/Rome", "timezone_mismatch"),  # feed publishes Etc/GMT-1
            ("RCJE26", "Etc/GMT-1", None),
            ("RCJE26", None, None),
            ("RCJE2025", "Europe/Rome", None),
        ],
    )
    def test_timezone_warnings(self, slug, timezone, warning):
        kinds = _kinds(_plan(slug, timezone=timezone, default_country="IT"))
        assert kinds & {"timezone_mismatch", "timezone_missing"} == (
            {warning} if warning else set()
        )


class TestPresenter:
    @pytest.mark.sweep
    def test_context_summary_and_grouped_warnings(self):
        ctx = plan_to_context(_plan("RCJI25", default_country="BR"))
        assert ctx["summary"]["leagues"]["create"] == 4
        assert ctx["summary"]["matches"]["create"] == 188
        assert ("Matches", ctx["summary"]["matches"]) in ctx["summary_rows"]
        assert (ctx["tournament_name"], ctx["tournament_action"]) == ("Salvador 2025", "create")
        sections = {css: groups for css, _title, groups in ctx["warning_sections"]}
        assert "country_unresolved" in {g["kind"] for g in sections["warning"]}
        dropped = next(g for g in sections["secondary"] if g["kind"] == "placeholder_dropped")
        assert dropped["label"] and any("154" in m for m in dropped["messages"])

    def test_timezone_shows_resolved_utc_offset(self):
        rcji25 = plan_to_context(_plan("RCJI25", default_country="BR"))
        assert (rcji25["timezone"], rcji25["timezone_offset"]) == ("Etc/GMT+3", "UTC-3")
        rcje26 = plan_to_context(_plan("RCJE26"))
        assert rcje26["timezone_offset"] == "UTC+1"
        assert rcje26["start_date"] <= rcje26["end_date"]
        assert _utc_offset_label("Asia/Kolkata", datetime.date(2025, 1, 1)) == "UTC+5:30"
        assert _utc_offset_label("Not/AZone", None) == ""
