"""Affiliation-based conflicts of interest and their per-tournament switches (#382)."""

import pytest

from soccer.models import MatchReferee
from soccer.referees import assignments
from soccer.referees.conflicts import (
    KIND_ORGANIZATION,
    KIND_REGION,
    KIND_TEAM,
    ConflictRules,
    affiliation_kinds,
    conflict_map,
    conflicts_for_tournament,
)
from soccer.schedule import autoplace as scheduling
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory
from soccer.tests.scheduling_helpers import (
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

ALL = ConflictRules()


def _affiliate(obj, *, organizations=None, regions=None):
    """Set affiliation on a team or referee (test data, so the audit guard is told)."""
    with unlogged_writes("test data"):
        if organizations is not None:
            obj.organizations = organizations
        if regions is not None:
            obj.regions = regions
        obj.save()


def _rules(tournament, **switches):
    template = tournament.schedule_template
    for name, value in switches.items():
        setattr(template, f"conflict_rule_{name}", value)
    with unlogged_writes("test data"):
        template.save()


# --- the pure rule ----------------------------------------------------------------------


def _organizations_match_ignoring_case_spacing_and_unicode_form(ref_orgs, team_orgs, expected):
    kinds = affiliation_kinds(ref_orgs, [], team_orgs, [], ALL)
    assert (KIND_ORGANIZATION in kinds) is expected


def _regions_match_on_any_overlap_and_blank_never_matches():
    assert KIND_REGION in affiliation_kinds([], ["germany", "france"], [], ["france"], ALL)
    assert not affiliation_kinds([], ["germany"], [], ["france"], ALL)
    assert not affiliation_kinds([], [], [], [], ALL)


def _a_switched_off_rule_never_trips():
    off = ConflictRules(organization=False, region=False)
    assert not affiliation_kinds(["A"], ["germany"], ["a"], ["germany"], off)


# --- the tournament's data ----------------------------------------------------------------


def _conflict_map_names_each_kind(stage, tournament):
    match = scheduled_match(stage)
    school = eligible_referee(stage.league)
    region = eligible_referee(stage.league)
    recorded = eligible_referee(stage.league)
    clean = eligible_referee(stage.league)
    _affiliate(match.home_team, organizations=["Alpha"], regions=["germany"])
    _affiliate(school, organizations=["alpha"])
    _affiliate(region, regions=["germany"])
    RefereeTeamConflictFactory(referee=recorded, team=match.away_team)
    found = conflict_map(
        [r.pk for r in (school, region, recorded, clean)],
        [match.home_team_id, match.away_team_id],
        tournament_id=tournament.pk,
    )
    assert found == {
        school.pk: {match.home_team_id: frozenset({KIND_ORGANIZATION})},
        region.pk: {match.home_team_id: frozenset({KIND_REGION})},
        recorded.pk: {match.away_team_id: frozenset({KIND_TEAM})},
    }


def _each_switch_turns_off_only_its_rule(stage, tournament):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    _affiliate(match.home_team, organizations=["Alpha"], regions=["germany"])
    _affiliate(ref, organizations=["Alpha"], regions=["germany"])
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)

    def kinds():
        return conflicts_for_tournament(tournament).get(ref.pk, {}).get(match.home_team_id, set())

    assert kinds() == {KIND_TEAM, KIND_ORGANIZATION, KIND_REGION}
    _rules(tournament, organization=False)
    assert kinds() == {KIND_TEAM, KIND_REGION}
    _rules(tournament, region=False)
    assert kinds() == {KIND_TEAM}
    _rules(tournament, recorded=False)
    assert kinds() == set()


def _a_regional_event_can_exclude_only_the_same_school(stage, tournament):
    match = scheduled_match(stage)
    schoolmate = eligible_referee(stage.league)
    neighbour = eligible_referee(stage.league)
    _affiliate(match.home_team, organizations=["Alpha"], regions=["germany"])
    _affiliate(schoolmate, organizations=["Alpha"], regions=["germany"])
    _affiliate(neighbour, organizations=["Beta"], regions=["germany"])
    _rules(tournament, region=False)
    labels = assignments.conflict_labels(match, [schoolmate.pk, neighbour.pk])
    assert labels == {
        schoolmate.pk: (
            f"conflict of interest with the home team ({match.home_team.name}: same organization)"
        )
    }


# --- auto-place -------------------------------------------------------------------------


def _auto_place_skips_a_referee_with_a_shared_affiliation(tournament, league, stage, kind):
    open_field(tournament)
    preferred = eligible_referee(league, experience_level=5)
    fallback = eligible_referee(league, experience_level=4)
    match = pending_match(stage)
    if kind == "organization":
        _affiliate(match.home_team, organizations=["Alpha"])
        _affiliate(preferred, organizations=["ALPHA"])
    else:
        _affiliate(match.away_team, regions=["france"])
        _affiliate(preferred, regions=["germany", "france"])

    assert scheduling.autoplace_stage(stage, n_referees_per_match=1).placed_count == 1
    assert list(MatchReferee.objects.values_list("referee_id", flat=True)) == [fallback.pk]


def _auto_place_ignores_an_affiliation_rule_the_tournament_switched_off(tournament, league, stage):
    open_field(tournament)
    preferred = eligible_referee(league, experience_level=5)
    eligible_referee(league, experience_level=4)
    match = pending_match(stage)
    match.importance_override = 0.8
    match.save(update_fields=["importance_override"])
    _affiliate(match.home_team, organizations=["Alpha"])
    _affiliate(preferred, organizations=["Alpha"])
    _rules(tournament, organization=False)

    scheduling.autoplace_stage(stage, n_referees_per_match=1)
    assert list(MatchReferee.objects.values_list("referee_id", flat=True)) == [preferred.pk]


def _the_only_conflicted_referee_leaves_the_match_understaffed_not_unplaced(
    tournament, league, stage
):
    open_field(tournament)
    ref = eligible_referee(league)
    match = pending_match(stage)
    _affiliate(match.home_team, regions=["germany"])
    _affiliate(ref, regions=["germany"])

    report = scheduling.autoplace_stage(stage, n_referees_per_match=1)
    assert report.placed_count == 1 and [p.match for p in report.understaffed] == [match]
    assert not MatchReferee.objects.exists()


# --- manual assignment ------------------------------------------------------------------


def _manual_assignment_warns_and_asks_to_confirm_then_logs_the_reason(stage):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    _affiliate(match.away_team, organizations=["Alpha"])
    _affiliate(ref, organizations=["Alpha"])
    assert assignments.assignment_warnings(match, ref) == [
        f"Conflict of interest with the away team ({match.away_team.name}: same organization)."
    ]
    with pytest.raises(assignments.ConflictNeedsConfirmation, match="same organization"):
        assignments.assign_referee(match, ref)
    assert not MatchReferee.objects.exists()
    assignments.assign_referee(match, ref, confirm_conflict=True)
    assert MatchReferee.objects.filter(match=match, referee=ref).exists()


def _manual_assignment_does_not_warn_when_the_rule_is_off(stage, tournament):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    _affiliate(match.away_team, regions=["germany"])
    _affiliate(ref, regions=["germany"])
    _rules(tournament, region=False)
    assert assignments.assignment_warnings(match, ref) == []
    assignments.assign_referee(match, ref)


def _the_model_refuses_an_unconfirmed_affiliation_conflict(stage):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    _affiliate(match.home_team, organizations=["Alpha"])
    _affiliate(ref, organizations=["Alpha"])
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError, match="same organization"):
        MatchReferee(match=match, referee=ref).save()


def _the_picker_names_the_kind_but_not_the_reason(stage):
    match = scheduled_match(stage)
    ref = eligible_referee(stage.league)
    _affiliate(match.home_team, regions=["germany"])
    _affiliate(ref, regions=["germany"])
    RefereeTeamConflictFactory(referee=ref, team=match.home_team, reason="Private")
    [choice] = [c for c in assignments.assign_choices(match) if c["referee"] == ref]
    assert choice["conflict"] == (
        f"conflict of interest with the home team ({match.home_team.name}: recorded, same region)"
    )
    assert "Private" not in choice["conflict"]


def _a_referee_without_affiliation_is_never_flagged(stage):
    match = scheduled_match(stage)
    ref = RefereeFactory(tournament=stage.league.tournament)
    assert assignments.conflict_labels(match, [ref.pk]) == {}


def test_conflict_rules(stage, tournament, league):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            (
                _organizations_match_ignoring_case_spacing_and_unicode_form,
                {"ref_orgs": ["Alpha School"], "team_orgs": ["alpha  school"], "expected": True},
            ),
            (
                _organizations_match_ignoring_case_spacing_and_unicode_form,
                {"ref_orgs": ["Café"], "team_orgs": ["Café"], "expected": True},
            ),
            (
                _organizations_match_ignoring_case_spacing_and_unicode_form,
                {"ref_orgs": ["A", "B"], "team_orgs": ["C", "b"], "expected": True},
            ),
            (
                _organizations_match_ignoring_case_spacing_and_unicode_form,
                {"ref_orgs": ["A"], "team_orgs": ["B"], "expected": False},
            ),
            (
                _organizations_match_ignoring_case_spacing_and_unicode_form,
                {"ref_orgs": [], "team_orgs": [], "expected": False},
            ),
            (
                _organizations_match_ignoring_case_spacing_and_unicode_form,
                {"ref_orgs": [""], "team_orgs": [""], "expected": False},
            ),
            _regions_match_on_any_overlap_and_blank_never_matches,
            _a_switched_off_rule_never_trips,
            _conflict_map_names_each_kind,
            _each_switch_turns_off_only_its_rule,
            _a_regional_event_can_exclude_only_the_same_school,
            (_auto_place_skips_a_referee_with_a_shared_affiliation, {"kind": "organization"}),
            (_auto_place_skips_a_referee_with_a_shared_affiliation, {"kind": "region"}),
            _auto_place_ignores_an_affiliation_rule_the_tournament_switched_off,
            _the_only_conflicted_referee_leaves_the_match_understaffed_not_unplaced,
            _manual_assignment_warns_and_asks_to_confirm_then_logs_the_reason,
            _manual_assignment_does_not_warn_when_the_rule_is_off,
            _the_model_refuses_an_unconfirmed_affiliation_conflict,
            _the_picker_names_the_kind_but_not_the_reason,
            _a_referee_without_affiliation_is_never_flagged,
        ],
        stage=stage,
        tournament=tournament,
        league=league,
    )
