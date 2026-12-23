import pytest
from auditlog.models import LogEntry

from soccer.models import Match, MatchReferee, RefereeTeamConflict
from soccer.referees import assignments
from soccer.tests.facets import cases, facet
from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory
from soccer.tests.scheduling_helpers import at, eligible_referee, scheduled_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return scheduled_match(stage)


@pytest.fixture
def bare_ref(tournament):
    """No availability, eligibility or conflicts."""
    return RefereeFactory(tournament=tournament)


def facet_warnings_empty_when_fully_eligible(match):
    assert assignments.assignment_warnings(match, eligible_referee(match.stage.league)) == []


def facet_warnings_flag_missing_window_and_league(match, bare_ref):
    warnings = assignments.assignment_warnings(match, bare_ref)
    assert warnings == [
        "No availability window covering this match slot.",
        f"Referee is not marked eligible for {match.stage.league.name}.",
    ]


def facet_warnings_flag_unscheduled_match_and_conflicts(match):
    ref = eligible_referee(match.stage.league)
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)
    match.scheduled_start = None
    assert assignments.assignment_warnings(match, ref) == [
        "Match is not scheduled yet — availability can't be checked.",
        f"Conflict of interest with the home team ({match.home_team.name}) "
        f"and away team ({match.away_team.name}).",
    ]


def _inactive(match, ref):
    ref.active = False
    return ref


def _other_tournament(match, ref):
    return RefereeFactory()


def _bye(match, ref):
    match.is_bye = True
    return ref


def _already_assigned(match, ref):
    assignments.assign_referee(match, ref)
    return ref


def facet_assign_hard_guards(match, bare_ref, breakage, role, message):
    ref = breakage(match, bare_ref) if breakage else bare_ref
    with pytest.raises(assignments.AssignmentError, match=message):
        assignments.assign_referee(match, ref, role=role)


def facet_assignable_excludes_inactive_and_already_assigned(tournament, match, bare_ref):
    other = RefereeFactory(tournament=tournament)
    RefereeFactory(tournament=tournament, active=False)
    assignments.assign_referee(match, bare_ref)
    assert list(assignments.assignable_referees(match)) == [other]


def facet_remove_referee_deletes_only_once(match, bare_ref):
    mr = assignments.assign_referee(match, bare_ref)
    assert assignments.remove_referee(match, mr.pk) is True
    assert not MatchReferee.objects.filter(pk=mr.pk).exists()
    assert assignments.remove_referee(match, mr.pk) is False


def _entries(model, **filters):
    return LogEntry.objects.get_for_model(model).filter(**filters).order_by("pk")


def facet_assign_asks_to_confirm_a_conflicted_referee(match, sides):
    ref = eligible_referee(match.stage.league)
    for side in sides:
        RefereeTeamConflictFactory(referee=ref, team=getattr(match, f"{side}_team"))
    with pytest.raises(assignments.ConflictNeedsConfirmation, match="conflict of interest") as exc:
        assignments.assign_referee(match, ref)
    assert exc.value.label == assignments.conflict_label(ref, match)
    assert not MatchReferee.objects.exists()


def facet_a_confirmed_conflict_is_assigned_and_marked_in_the_audit_log(match):
    ref = eligible_referee(match.stage.league)
    RefereeTeamConflictFactory(referee=ref, team=match.home_team, reason="Private")
    row = assignments.assign_referee(match, ref, confirm_conflict=True)
    assert row.referee == ref
    [entry] = _entries(MatchReferee, action=LogEntry.Action.CREATE)
    assert entry.additional_data["event"] == assignments.CONFLICT_OVERRIDE_EVENT
    assert entry.additional_data["conflict"] == (
        f"conflict of interest with the home team ({match.home_team.name})"
    )
    assert "Private" not in str(entry.additional_data)


def facet_a_plain_assignment_carries_no_override_marker(match):
    assignments.assign_referee(match, eligible_referee(match.stage.league), confirm_conflict=True)
    [entry] = _entries(MatchReferee, action=LogEntry.Action.CREATE)
    assert "conflict" not in entry.additional_data


def facet_assign_choices_name_a_conflict_without_the_reason(tournament, match):
    free = eligible_referee(match.stage.league)
    conflicted = eligible_referee(match.stage.league)
    RefereeTeamConflictFactory(referee=conflicted, team=match.home_team, reason="Private")
    RefereeTeamConflictFactory(referee=conflicted, team=match.away_team, reason="Private")
    RefereeTeamConflictFactory(referee=free)  # a conflict with a team not in this match
    choices = {
        choice["referee"]: choice["conflict"] for choice in assignments.assign_choices(match)
    }
    assert choices[free] is None
    assert choices[conflicted] == (
        "conflict of interest with the home team "
        f"({match.home_team.name}) and away team ({match.away_team.name})"
    )


# --- update_conflicts: adding a conflict for a team the referee still has to referee ------


def facet_update_conflicts_asks_before_unassigning_and_writes_nothing(match):
    ref = eligible_referee(match.stage.league)
    assignments.assign_referee(match, ref)
    with pytest.raises(assignments.UnassignNeedsConfirmation) as exc:
        assignments.update_conflicts(ref, add=[match.home_team_id])
    assert exc.value.matches == [match]
    assert match.code in str(exc.value)
    assert not RefereeTeamConflict.objects.exists()
    assert MatchReferee.objects.filter(match=match, referee=ref).exists()


def facet_update_conflicts_unassigns_the_confirmed_matches(match):
    ref = eligible_referee(match.stage.league)
    other = eligible_referee(match.stage.league)
    assignments.assign_referee(match, ref)
    assignments.assign_referee(match, other, MatchReferee.Role.ASSISTANT)
    version = Match.objects.get(pk=match.pk).version

    assignments.update_conflicts(ref, add=[match.away_team_id], unassign=[match.pk])

    assert list(ref.conflicts.values_list("team_id", flat=True)) == [match.away_team_id]
    assert list(match.match_referees.values_list("referee_id", flat=True)) == [other.pk]
    assert Match.objects.get(pk=match.pk).version == version + 1
    [entry] = _entries(MatchReferee, action=LogEntry.Action.DELETE)
    assert entry.additional_data["event"] == assignments.CONFLICT_UNASSIGN_EVENT
    assert entry.additional_data["conflict"] == (
        f"conflict of interest with the away team ({match.away_team.name})"
    )


def facet_update_conflicts_asks_again_for_a_match_assigned_since(match, stage):
    ref = eligible_referee(match.stage.league)
    later = scheduled_match(stage, start=at(stage.league.tournament, 11), home_team=match.home_team)
    assignments.assign_referee(match, ref)
    assignments.assign_referee(later, ref)
    with pytest.raises(assignments.UnassignNeedsConfirmation) as exc:
        assignments.update_conflicts(ref, add=[match.home_team_id], unassign=[match.pk])
    assert {m.pk for m in exc.value.matches} == {match.pk, later.pk}
    assert MatchReferee.objects.filter(referee=ref).count() == 2
    assert not RefereeTeamConflict.objects.exists()


def facet_update_conflicts_leaves_played_and_cancelled_matches_alone(match, status):
    ref = eligible_referee(match.stage.league)
    assignments.assign_referee(match, ref)
    with unlogged_writes("test data: a played or cancelled match"):
        Match.objects.filter(pk=match.pk).update(status=status)
    assignments.update_conflicts(ref, add=[match.home_team_id])
    assert MatchReferee.objects.filter(match=match, referee=ref).exists()
    assert ref.conflicts.count() == 1


def facet_referees_can_be_added_to_and_removed_from_a_played_match(match):
    """W-26: who officiated is part of the record, so a played match takes referees too."""
    ref = eligible_referee(match.stage.league)
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    match.refresh_from_db()
    mr = assignments.assign_referee(match, ref, confirm_played=True)
    assert match.is_assignable and mr.match_id == match.pk
    assert assignments.remove_referee(match, mr.pk, confirm_played=True)


def facet_cancelled_matches_still_refuse_referee_changes(match):
    ref = eligible_referee(match.stage.league)
    with unlogged_writes("test data: a cancelled match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
    match.refresh_from_db()
    with pytest.raises(assignments.AssignmentError, match="scheduled or played"):
        assignments.assign_referee(match, ref)


def facet_update_conflicts_skips_teams_that_already_have_a_conflict(match):
    ref = eligible_referee(match.stage.league)
    RefereeTeamConflictFactory(referee=ref, team=match.home_team, reason="Kept")
    assignments.assign_referee(match, ref, confirm_conflict=True)  # a confirmed override
    assignments.update_conflicts(ref, add=[match.home_team_id], reason="New")
    assert list(ref.conflicts.values_list("reason", flat=True)) == ["Kept"]
    assert MatchReferee.objects.filter(match=match, referee=ref).exists()


@pytest.mark.django_db
def test_scenarios(request, match):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, match) as get:  # warnings_empty_when_fully_eligible
        facet_warnings_empty_when_fully_eligible(match=match)
    with facet(request, match) as get:  # warnings_flag_missing_window_and_league
        facet_warnings_flag_missing_window_and_league(match=match, bare_ref=get("bare_ref"))
    with facet(request, match) as get:  # warnings_flag_unscheduled_match_and_conflicts
        facet_warnings_flag_unscheduled_match_and_conflicts(match=match)
    for p0 in cases(
        "breakage, role, message",
        [
            (None, "umpire", "role"),
            (_inactive, "main", "active"),
            (_other_tournament, "main", "different tournament"),
            (_bye, "main", "bye"),
            (_already_assigned, "main", "already assigned"),
        ],
    ):
        with facet(request, match) as get:  # assign_hard_guards
            facet_assign_hard_guards(match=match, bare_ref=get("bare_ref"), **p0)
    with facet(request, match) as get:  # assignable_excludes_inactive_and_already_assigned
        facet_assignable_excludes_inactive_and_already_assigned(
            tournament=get("tournament"), match=match, bare_ref=get("bare_ref")
        )
    with facet(request, match) as get:  # remove_referee_deletes_only_once
        facet_remove_referee_deletes_only_once(match=match, bare_ref=get("bare_ref"))
    for p0 in cases("sides", [("home",), ("away",), ("home", "away")]):
        with facet(request, match) as get:  # assign_asks_to_confirm_a_conflicted_referee
            facet_assign_asks_to_confirm_a_conflicted_referee(match=match, **p0)
    with facet(
        request, match
    ) as get:  # a_confirmed_conflict_is_assigned_and_marked_in_the_audit_log
        facet_a_confirmed_conflict_is_assigned_and_marked_in_the_audit_log(match=match)
    with facet(request, match) as get:  # a_plain_assignment_carries_no_override_marker
        facet_a_plain_assignment_carries_no_override_marker(match=match)
    with facet(request, match) as get:  # assign_choices_name_a_conflict_without_the_reason
        facet_assign_choices_name_a_conflict_without_the_reason(
            tournament=get("tournament"), match=match
        )
    with facet(
        request, match
    ) as get:  # update_conflicts_asks_before_unassigning_and_writes_nothing
        facet_update_conflicts_asks_before_unassigning_and_writes_nothing(match=match)
    with facet(request, match) as get:  # update_conflicts_unassigns_the_confirmed_matches
        facet_update_conflicts_unassigns_the_confirmed_matches(match=match)
    with facet(request, match) as get:  # update_conflicts_asks_again_for_a_match_assigned_since
        facet_update_conflicts_asks_again_for_a_match_assigned_since(
            match=match, stage=get("stage")
        )
    for p0 in cases("status", [Match.Status.COMPLETED, Match.Status.CANCELLED]):
        with facet(
            request, match
        ) as get:  # update_conflicts_leaves_played_and_cancelled_matches_alone
            facet_update_conflicts_leaves_played_and_cancelled_matches_alone(match=match, **p0)
    with facet(request, match) as get:  # referees_can_be_added_to_and_removed_from_a_played_match
        facet_referees_can_be_added_to_and_removed_from_a_played_match(match=match)
    with facet(request, match) as get:  # cancelled_matches_still_refuse_referee_changes
        facet_cancelled_matches_still_refuse_referee_changes(match=match)
    with facet(request, match) as get:  # update_conflicts_skips_teams_that_already_have_a_conflict
        facet_update_conflicts_skips_teams_that_already_have_a_conflict(match=match)
