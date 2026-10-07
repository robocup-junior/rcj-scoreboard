import pytest
from auditlog.models import LogEntry

from core.audit import actor_context
from core.tests.factories import UserFactory
from soccer import assignments
from soccer.models import MatchReferee
from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory
from soccer.tests.scheduling_helpers import eligible_referee, scheduled_match

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return scheduled_match(stage)


@pytest.fixture
def bare_ref(tournament):
    """No availability, eligibility or conflicts."""
    return RefereeFactory(tournament=tournament)


def test_warnings_empty_when_fully_eligible(match):
    assert assignments.assignment_warnings(match, eligible_referee(match.stage.league)) == []


def test_warnings_flag_missing_window_and_league(match, bare_ref):
    warnings = assignments.assignment_warnings(match, bare_ref)
    assert warnings == [
        "No availability window covering this match slot.",
        f"Referee is not marked eligible for {match.stage.league.name}.",
    ]


def test_warnings_flag_unscheduled_match_and_conflicts(match):
    ref = eligible_referee(match.stage.league)
    RefereeTeamConflictFactory(referee=ref, team=match.home_team)
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)
    match.scheduled_start = None
    assert assignments.assignment_warnings(match, ref) == [
        "Match is not scheduled yet — availability can't be checked.",
        "Referee has a conflict with the home and away teams.",
    ]


def test_assign_succeeds_without_any_window(match, bare_ref):
    mr = assignments.assign_referee(match, bare_ref, role="main")
    assert mr.role == "main"
    assert MatchReferee.objects.filter(match=match, referee=bare_ref).count() == 1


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


@pytest.mark.parametrize(
    "breakage, role, message",
    [
        (None, "umpire", "role"),
        (_inactive, "main", "active"),
        (_other_tournament, "main", "different tournament"),
        (_bye, "main", "bye"),
        (_already_assigned, "main", "already assigned"),
    ],
)
def test_assign_hard_guards(match, bare_ref, breakage, role, message):
    ref = breakage(match, bare_ref) if breakage else bare_ref
    with pytest.raises(assignments.AssignmentError, match=message):
        assignments.assign_referee(match, ref, role=role)


def test_assignable_excludes_inactive_and_already_assigned(tournament, match, bare_ref):
    other = RefereeFactory(tournament=tournament)
    RefereeFactory(tournament=tournament, active=False)
    assignments.assign_referee(match, bare_ref)
    assert list(assignments.assignable_referees(match)) == [other]


def test_remove_referee_deletes_only_once(match, bare_ref):
    mr = assignments.assign_referee(match, bare_ref)
    assert assignments.remove_referee(match, mr.pk) is True
    assert not MatchReferee.objects.filter(pk=mr.pk).exists()
    assert assignments.remove_referee(match, mr.pk) is False


def test_assign_writes_a_create_entry_despite_bulk_create(match, bare_ref):
    user = UserFactory()
    with actor_context(user):
        row = assignments.assign_referee(match, bare_ref, MatchReferee.Role.ASSISTANT)
    entry = LogEntry.objects.get_for_object(row).get()
    assert (entry.action, entry.actor_id) == (LogEntry.Action.CREATE, user.pk)
    assert entry.changes_dict["role"] == ["None", MatchReferee.Role.ASSISTANT]
    assert entry.changes_dict["referee"] == ["None", str(bare_ref.pk)]
