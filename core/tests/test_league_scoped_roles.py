"""A league organizer's role may be limited to some leagues of its sport: it counts only there."""

import importlib

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.forms.volunteer import VolunteerForm
from core.people.league_limits import NO_LEAGUE, field_name, no_limit_name, set_league_limit
from core.people.service import grantable_keys, permission_role
from core.roles import Cap
from core.scopes import staff_snapshot
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from core.tests.person_page_helpers import person_url, post_person_page
from documents.review_mail import docs_managers
from interviews.assign import interviewer_users
from tests.helpers import give_permission, make_caller

pytestmark = pytest.mark.django_db

KEY = "soccer.committee"
NAME = {"first_name": "Eva", "last_name": "Lind"}  # a person grant_permission made has neither


def _limited_holder(tournament, leagues, *, by):
    user = UserFactory()
    assignment = give_permission(user, tournament, KEY, by=by)
    set_league_limit(assignment, leagues, limited=True, by=by)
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
            set_league_limit(assignment, leagues, limited=True, by=host)
    assignment.refresh_from_db()
    assert not assignment.limited


def test_only_an_organizer_limits_a_role():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    assignment = give_permission(UserFactory(), tournament, KEY)
    with pytest.raises(PermissionDenied):
        set_league_limit(assignment, [league], limited=True, by=UserFactory())


def test_only_a_league_organizer_role_takes_a_limit():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    assignment = give_permission(UserFactory(), tournament, "soccer.inspector")
    with pytest.raises(ValidationError):
        set_league_limit(assignment, [league], limited=True, by=host)


def test_an_unrelated_save_keeps_a_limit_whose_leagues_were_deleted(host_client, tournament, host):
    gone = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueFactory(tournament=tournament, league_type="soccer")
    user, assignment = _limited_holder(tournament, [gone], by=host)
    gone.delete()
    response = post_person_page(host_client, tournament, assignment.person, **NAME)
    assert response.status_code == 302
    assignment.refresh_from_db()
    assert assignment.limited
    assert Cap.RESULTS_ENTER not in staff_snapshot(user, tournament).caps(sport="soccer")


@pytest.mark.parametrize(
    ("no_limit", "picked", "message"),
    [(None, False, NO_LEAGUE), ("on", True, "Clear these leagues, or untick No limit.")],
    ids=["no-league", "leagues-with-no-limit"],
)
def test_a_limit_that_cannot_be_saved_is_refused(
    host_client, tournament, host, no_limit, picked, message
):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    _, assignment = _limited_holder(tournament, [league], by=host)
    fields = {no_limit_name(KEY): no_limit, field_name(KEY): [league.pk] if picked else None}
    response = post_person_page(host_client, tournament, assignment.person, **NAME, **fields)
    assert response.context["form"].errors == {field_name(KEY): [message]}
    assert list(assignment.leagues.all()) == [league]


def test_no_limit_lifts_the_limit(host_client, tournament, host):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user, assignment = _limited_holder(tournament, [league], by=host)
    fields = {**NAME, no_limit_name(KEY): "on"}
    assert post_person_page(host_client, tournament, assignment.person, **fields).status_code == 302
    assert Cap.RESULTS_ENTER in staff_snapshot(user, tournament).caps(sport="soccer")


@pytest.mark.parametrize("deleted", [True, False])
def test_the_person_page_warns_when_a_limit_lost_all_its_leagues(
    host_client, tournament, host, deleted
):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    _, assignment = _limited_holder(tournament, [league], by=host)
    if deleted:
        league.delete()
    page = host_client.get(person_url(tournament, assignment.person)).content.decode()
    assert ("data-empty-limit" in page) is deleted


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
