"""A league organizer's role may be limited to some leagues of its sport: it counts only there."""

import importlib

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.forms.volunteer import VolunteerForm
from core.people.league_limits import field_name, save_league_limits, set_league_limit
from core.people.service import grantable_keys, permission_role
from core.roles import Cap
from core.scopes import staff_snapshot
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from documents.review_mail import docs_managers
from interviews.assign import interviewer_users
from tests.helpers import give_permission, make_caller

pytestmark = pytest.mark.django_db

KEY = "soccer.committee"


def _limited_holder(tournament, leagues, *, by):
    user = UserFactory()
    assignment = give_permission(user, tournament, KEY, by=by)
    set_league_limit(assignment, leagues, by=by)
    return user, assignment


def test_limited_role_counts_only_in_its_leagues():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    mine = LeagueFactory(tournament=tournament, league_type="soccer")
    other = LeagueFactory(tournament=tournament, league_type="soccer")
    user, _ = _limited_holder(tournament, [mine], by=host)
    snapshot = staff_snapshot(user, tournament)
    assert Cap.RESULTS_ENTER in snapshot.caps(mine)
    assert Cap.RESULTS_ENTER not in snapshot.caps(other)
    assert Cap.RESULTS_ENTER not in snapshot.caps(sport="soccer")


def test_unlimited_role_counts_in_every_league():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user = UserFactory()
    give_permission(user, tournament, KEY)
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(league)


def test_deleting_a_limited_league_does_not_widen_the_role():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    gone = LeagueFactory(tournament=tournament, league_type="soccer")
    other = LeagueFactory(tournament=tournament, league_type="soccer")
    user, _ = _limited_holder(tournament, [gone], by=host)
    gone.delete()
    snapshot = staff_snapshot(user, tournament)
    assert KEY not in snapshot.held_keys
    assert Cap.RESULTS_ENTER not in snapshot.caps(other)
    assert Cap.RESULTS_ENTER not in snapshot.caps(sport="soccer")


def test_limited_organizer_gives_no_roles():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user, _ = _limited_holder(tournament, [league], by=host)
    assert KEY not in grantable_keys(user, tournament)


def test_limit_picks_leagues_of_this_tournament_and_sport():
    tournament, other = TournamentFactory(), TournamentFactory()
    host = make_caller("host", tournament)
    assignment = give_permission(UserFactory(), tournament, KEY)
    rescue = LeagueFactory(tournament=tournament, league_type="rescue")
    foreign = LeagueFactory(tournament=other, league_type="soccer")
    for leagues in ([rescue], [foreign]):
        with pytest.raises(ValidationError):
            set_league_limit(assignment, leagues, by=host)
    assignment.refresh_from_db()
    assert not assignment.limited


def test_only_an_organizer_limits_a_role():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    assignment = give_permission(UserFactory(), tournament, KEY)
    with pytest.raises(PermissionDenied):
        set_league_limit(assignment, [league], by=UserFactory())


def test_only_a_league_organizer_role_takes_a_limit():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    assignment = give_permission(UserFactory(), tournament, "soccer.inspector")
    with pytest.raises(ValidationError):
        set_league_limit(assignment, [league], by=host)


def test_an_empty_pick_lifts_the_limit():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user, assignment = _limited_holder(tournament, [league], by=host)
    save_league_limits(assignment.person, {field_name(KEY): []}, by=host)
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")


def test_limited_organizer_is_asked_only_about_its_leagues():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    mine = LeagueFactory(tournament=tournament, league_type="soccer")
    other = LeagueFactory(tournament=tournament, league_type="soccer")
    user, _ = _limited_holder(tournament, [mine], by=host)
    assert user in docs_managers(mine)
    assert user not in docs_managers(other)
    assert user in interviewer_users(mine, by_hand=True)
    assert user not in interviewer_users(other, by_hand=True)


def test_a_limit_needs_the_role_ticked():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    permission_role(tournament, KEY)
    name = field_name(KEY)
    base = {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.org"}
    base |= {"gender": "female", "age": "31", "country": "GB", "english_proficiency": "native"}
    unticked = VolunteerForm({**base, name: [league.pk]}, tournament=tournament)
    assert name in unticked.errors
    ticked = {**base, name: [league.pk], "assigned_roles": [KEY], "link_account": "on"}
    assert VolunteerForm(ticked, tournament=tournament).is_valid()


def test_going_back_past_0004_is_refused_while_a_role_is_limited():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    _limited_holder(tournament, [league], by=make_caller("host", tournament))
    migration = importlib.import_module("core.migrations.0004_league_limited_organizer")
    with pytest.raises(RuntimeError, match="Lift those limits first"):
        migration.backwards(MigrationExecutor(connection).loader.project_state().apps, None)
