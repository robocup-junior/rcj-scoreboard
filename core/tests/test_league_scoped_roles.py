"""A league organizer's role may be limited to some leagues of its sport: it counts only there."""

import importlib

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core.forms.volunteer import VolunteerForm
from core.models import EventCategory
from core.people.league_limits import NO_LEAGUE, field_name, no_limit_name, set_league_limit
from core.people.service import grantable_keys, permission_role
from core.roles import Cap
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.item_people_helpers import _url
from core.tests.person_page_helpers import opened_page, person_url, post_person_page
from documents.review_mail import docs_managers
from interviews.assign import interviewer_users
from interviews.interviewer import todo_count
from interviews.models import InterviewAssignment
from interviews.tests.factories import InterviewFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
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


def test_limited_organizer_gets_the_match_controls_of_its_league(client, tournament, host):
    mine = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueFactory(tournament=tournament, league_type="soccer")
    match = MatchFactory(stage__league=mine)
    with unlogged_writes("test data: a reported match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED, home_goals=3, away_goals=1
        )
    user, _ = _limited_holder(tournament, [mine], by=host)
    client.force_login(user)
    url = reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "number": match.number})
    page = client.get(url).content.decode()
    assert "Reopen match" in page
    assert 'class="card-header">Referees<' in page


def test_a_need_saved_with_the_old_committee_name_keeps_its_role(host_client, tournament):
    category = EventCategory.objects.filter(tournament=tournament).first()
    old = {"role": KEY, "label": "Soccer committee", "count": 1}
    with unlogged_writes("test data: a need saved before core.0004"):
        EventCategory.objects.filter(pk=category.pk).update(needs=[old])
    response = host_client.post(
        _url("event_categories", tournament),
        {
            f"label_{category.pk}": category.label,
            f"need_label_{category.pk}": ["Soccer committee"],
            f"need_count_{category.pk}": ["1"],
        },
    )
    assert response.status_code == 302
    category.refresh_from_db()
    assert category.needs == [old]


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


def test_narrowing_a_limit_drops_the_interview_assignments_outside_it():
    tournament = TournamentFactory()
    host = make_caller("host", tournament)
    kept = LeagueFactory(tournament=tournament, league_type="soccer")
    left = LeagueFactory(tournament=tournament, league_type="soccer")
    user = UserFactory()
    assignment = give_permission(user, tournament, KEY, by=host)
    for league in (kept, left):
        InterviewAssignment.objects.create(
            interview=InterviewFactory(league=league),
            team=TeamFactory(league=league),
            interviewer=user,
        )
    set_league_limit(assignment, [kept], limited=True, by=host)
    assigned = InterviewAssignment.objects.filter(interviewer=user)
    assert set(assigned.values_list("interview__league", flat=True)) == {kept.pk}


def test_limited_organizer_configures_only_its_leagues_interviews(client, tournament, league, host):
    other = LeagueFactory(tournament=tournament, league_type="soccer")
    mine = InterviewFactory(league=league)
    excluded = InterviewFactory(league=other)
    user, _ = _limited_holder(tournament, [league], by=host)
    client.force_login(user)

    def url(name, **kwargs):
        return reverse(f"interviews:{name}", kwargs={"slug": tournament.slug, **kwargs})

    hub = client.get(url("hub"), {"sport": "soccer"})
    assert hub.status_code == 200
    assert [row["league"] for row in hub.context["rows"]] == [league]
    assert client.get(url("interview_edit", pk=mine.pk)).status_code == 200
    assert client.post(url("interview_delete", pk=excluded.pk)).status_code == 404
    assert client.get(url("hub"), {"sport": "rescue"}).status_code == 403
    assert client.get(url("templates")).status_code == 403  # Templates belong to a whole sport.


def test_a_limited_organizer_finds_the_interviews_of_its_leagues(client, tournament, host):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    LeagueFactory(tournament=tournament, league_type="soccer")
    user, _ = _limited_holder(tournament, [league], by=host)
    InterviewAssignment.objects.create(
        interview=InterviewFactory(league=league),
        team=TeamFactory(league=league, name="Alpha"),
        interviewer=user,
    )
    client.force_login(user)
    url = reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})
    assert "Alpha" in client.get(url).content.decode()
    assert todo_count(user, tournament) == 1


def test_an_old_page_keeps_a_limit_set_after_it_was_opened(host_client, tournament, host):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    user = UserFactory()
    assignment = give_permission(user, tournament, KEY, by=host)
    old = opened_page(
        host_client, tournament, assignment.person, **NAME, no_limit_soccer_committee="on"
    )
    set_league_limit(assignment, [league], limited=True, by=host)
    response = host_client.post(person_url(tournament, assignment.person), old)
    assert response.status_code == 302
    assert list(assignment.leagues.all()) == [league]
    assert Cap.RESULTS_ENTER not in staff_snapshot(user, tournament).caps(sport="soccer")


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


def test_organizer_rename_keeps_existing_application_and_decided_wishes(tournament, league):
    old = "Soccer committee"
    role = permission_role(tournament, KEY)
    role.name = old
    role.save(update_fields=["name"])
    RoleFactory(tournament=tournament, league=league, name=old)
    wish = {"rank": 1, "role_name": old, "league": None}
    local = {"rank": 2, "role_name": old, "league": league.name}
    applicant = PersonFactory(
        tournament=tournament,
        preferred_roles=[wish],
        application_decided={"wishes": [wish], "note": "Available Friday"},
    )
    changed = PersonFactory(tournament=tournament, application_decided={"wishes": [wish, local]})
    migration = importlib.import_module("core.migrations.0004_league_limited_organizer")
    apps = MigrationExecutor(connection).loader.project_state().apps

    migration.forwards(apps, None)

    applicant.refresh_from_db()
    changed.refresh_from_db()
    renamed = {**wish, "role_name": "Soccer: League organizer"}
    assert applicant.wished_sports() == {"soccer"}
    assert applicant.preferred_roles == [renamed]
    assert applicant.application_decided == {"wishes": [renamed], "note": "Available Friday"}
    assert changed.application_decided == {"wishes": [renamed, local]}


def test_going_back_past_0004_is_refused_while_a_role_is_limited():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    _limited_holder(tournament, [league], by=make_caller("host", tournament))
    migration = importlib.import_module("core.migrations.0004_league_limited_organizer")
    with pytest.raises(RuntimeError, match="Lift those limits first"):
        migration.backwards(MigrationExecutor(connection).loader.project_state().apps, None)
