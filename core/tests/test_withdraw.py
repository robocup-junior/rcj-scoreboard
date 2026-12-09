"""A volunteer withdraws (``core.people.withdraw``): before any recorded work everything of theirs
goes and their future seats are freed; afterwards the page says why not and the server refuses."""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.apps import apps
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import PendingToast, User
from core.people.models import Person, PersonAvailability, RoleAssignment
from core.people.service import give_role, permission_role, referee_role
from core.people.withdraw import (
    BLOCKS_WITHDRAWAL,
    DELETED_ON_WITHDRAW,
    WithdrawRefused,
    helped,
    withdraw,
)
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from documents.models import Review, ReviewOffer
from documents.tests.factories import DocumentFactory, ReviewFactory, SubmissionFactory
from interviews.models import InterviewAssignment, InterviewScore
from interviews.tests.factories import InterviewFactory
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match, MatchReferee, Referee, RefereeLeagueEligibility
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
    report_match,
)
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    return public_tournament


@pytest.fixture
def volunteer(tour):
    """An approved volunteer with an account: the referee role and record (a league and a
    conflict), days, a review offer and the Rescue judge role."""
    user = UserFactory()
    soccer = LeagueFactory(tournament=tour, league_type="soccer")
    referee = RefereeFactory(
        tournament=tour,
        person__user=user,
        person__status=Person.Status.APPROVED,
        person__applied_at=timezone.now(),
    )
    person = referee.person
    RefereeLeagueEligibilityFactory(referee=referee, league=soccer)
    RefereeTeamConflictFactory(referee=referee, team=TeamFactory(league=soccer))
    give_role(person, referee_role(tour))
    give_role(person, permission_role(tour, "rescue.judge"))
    tz = zoneinfo.ZoneInfo(tour.timezone)
    start = datetime.datetime.combine(tour.start_date, datetime.time(9), tzinfo=tz)
    PersonAvailability.objects.create(
        person=person, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    document = DocumentFactory(league=soccer, requirement="off")
    ReviewOffer.objects.create(person=person, document=document, count=3)
    return person


def _post(client, tour):
    return client.post(reverse("tournament:volunteer_withdraw", kwargs={"slug": tour.slug}))


def _page(client, tour):
    return client.get(reverse("tournament:volunteer_form", kwargs={"slug": tour.slug}))


@pytest.fixture
def me(volunteer):
    client = Client()
    client.force_login(volunteer.user)
    return client


def _soccer_match(tour, referee, *, status=Match.Status.SCHEDULED):
    league = referee.league_eligibilities.first().league
    start = datetime.datetime.combine(
        tour.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )
    match = MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )
    seat = MatchRefereeFactory(match=match, referee=referee)
    if status != Match.Status.SCHEDULED:
        report_match(match, 1, 0, status=status)
    return seat


# -- before any recorded work -------------------------------------------------------------------


def test_withdrawing_removes_everything_and_frees_the_future_seats(tour, volunteer, me):
    user, referee = volunteer.user, volunteer.referee
    seat = _soccer_match(tour, referee)
    rescue_league = LeagueFactory(tournament=tour, league_type="rescue")
    run = RescueRunFactory(stage=StageFactory(league=rescue_league, league_app="rescue"))
    RunPerson.objects.create(run=run, user=user, role="rescue.judge")
    submission = SubmissionFactory(team=TeamFactory(league=rescue_league))
    draft = ReviewFactory(submission=submission, reviewer=user)
    interview = InterviewFactory(league=rescue_league)
    InterviewAssignment.objects.create(interview=interview, team=submission.team, interviewer=user)

    assert helped(volunteer) == []
    assert "Withdraw" in _page(me, tour).content.decode()
    response = _post(me, tour)

    assert response.status_code == 302
    assert not Person.objects.filter(pk=volunteer.pk).exists()
    assert not Referee.objects.filter(pk=referee.pk).exists()
    assert not RefereeLeagueEligibility.objects.filter(referee_id=referee.pk).exists()
    assert not RoleAssignment.objects.filter(person_id=volunteer.pk).exists()
    assert not PersonAvailability.objects.filter(person_id=volunteer.pk).exists()
    assert not ReviewOffer.objects.filter(person_id=volunteer.pk).exists()
    assert not MatchReferee.objects.filter(pk=seat.pk).exists()
    assert Match.objects.filter(pk=seat.match_id).exists()  # the match stays, unstaffed
    assert not RunPerson.objects.filter(user=user).exists()
    assert RescueRun.objects.filter(pk=run.pk).exists()
    assert not Review.objects.filter(pk=draft.pk).exists()
    assert not InterviewAssignment.objects.filter(interviewer=user).exists()
    assert User.objects.filter(pk=user.pk).exists()  # the account stays


def test_the_withdrawal_is_in_the_audit_log_and_told_to_the_committee(tour, volunteer, me):
    soccer_chair = make_caller("soccer.committee", tour)
    rescue_chair = make_caller("rescue.committee", tour)
    host = make_caller("host", tour)
    pk, user = volunteer.pk, volunteer.user
    _post(me, tour)

    entry = LogEntry.objects.filter(
        object_pk=str(pk), action=LogEntry.Action.DELETE, content_type__model="person"
    ).get()
    assert entry.actor_id == user.pk
    assert entry.additional_data["tournament_id"] == tour.pk
    assert entry.additional_data["reason"] == "the volunteer withdrew their application"
    told = {t.recipient_id for t in PendingToast.objects.filter(text__contains="withdrew from")}
    # A referee: the organizers and the Soccer committee hear it; a Rescue judge's committee too.
    assert {host.pk, soccer_chair.pk, rescue_chair.pk} <= told
    assert user.pk not in told


def test_a_committee_of_another_sport_is_not_told(tour):
    user = UserFactory()
    person = PersonFactory(
        tournament=tour, user=user, status=Person.Status.APPROVED, applied_at=timezone.now()
    )
    person.set_disciplines(["soccer"])
    person.save()
    soccer_chair = make_caller("soccer.committee", tour)
    onstage_chair = make_caller("onstage.committee", tour)
    client = Client()
    client.force_login(user)
    _post(client, tour)
    told = set(PendingToast.objects.values_list("recipient_id", flat=True))
    assert soccer_chair.pk in told and onstage_chair.pk not in told


# -- recorded work blocks it ----------------------------------------------------------------------


def _played_match(tour, volunteer):
    _soccer_match(tour, volunteer.referee, status=Match.Status.COMPLETED)


def _judged_run(tour, volunteer, status=RescueRun.Status.SCORED):
    league = LeagueFactory(tournament=tour, league_type="rescue")
    run = RescueRunFactory(stage=StageFactory(league=league, league_app="rescue"), status=status)
    RunPerson.objects.create(run=run, user=volunteer.user, role="rescue.judge")


def _marked_a_no_show(tour, volunteer):
    _judged_run(tour, volunteer, status=RescueRun.Status.NO_SHOW)


def _submitted_review(tour, volunteer):
    league = LeagueFactory(tournament=tour, league_type="rescue")
    ReviewFactory(
        submission=SubmissionFactory(team=TeamFactory(league=league)),
        reviewer=volunteer.user,
        submitted_at=timezone.now(),
    )


def _scored_interview(tour, volunteer):
    league = LeagueFactory(tournament=tour, league_type="rescue")
    InterviewScore.objects.create(
        interview=InterviewFactory(league=league),
        team=TeamFactory(league=league),
        interviewer=volunteer.user,
        submitted_at=timezone.now(),
    )


def _inspected(tour, volunteer):
    from inspection.tests.factories import InspectionFactory, RobotFactory

    league = LeagueFactory(tournament=tour, league_type="soccer")
    robot = RobotFactory(team=TeamFactory(league=league))
    InspectionFactory(robot=robot, inspected_by=volunteer.user)


def _entered_a_result(tour, volunteer):
    league = LeagueFactory(tournament=tour, league_type="soccer")
    match = MatchFactory(stage=StageFactory(league=league))
    report_match(match, 2, 1, reporter=volunteer.user)


def _ran_a_calendar_item(tour, volunteer):
    from core.team_events.models import TeamEvent, TeamEventReferee

    start = timezone.now() - datetime.timedelta(hours=3)
    event = TeamEvent.objects.create(
        tournament=tour,
        name="Interviews",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
    )
    TeamEventReferee.objects.create(teamevent=event, referee=volunteer.referee)


@pytest.mark.parametrize(
    "work",
    [
        _played_match,
        _ran_a_calendar_item,
        _judged_run,
        _marked_a_no_show,
        _submitted_review,
        _scored_interview,
        _inspected,
        _entered_a_result,
    ],
)
def test_recorded_work_hides_the_button_and_the_server_refuses(tour, volunteer, me, work):
    work(tour, volunteer)

    assert helped(volunteer)
    html = _page(me, tour).content.decode()
    assert "You&#x27;ve already helped at this tournament" in html or (
        "You've already helped at this tournament" in html
    )
    assert "Withdraw</button>" not in html

    response = _post(me, tour)
    assert response.status_code == 302
    assert Person.objects.filter(pk=volunteer.pk).exists()
    assert Referee.objects.filter(person=volunteer).exists()
    assert RoleAssignment.objects.filter(person=volunteer).exists()
    with pytest.raises(WithdrawRefused):
        withdraw(volunteer)


def test_a_seat_on_a_match_that_has_started_without_a_result_counts_as_helping(tour, volunteer, me):
    seat = _soccer_match(tour, volunteer.referee)
    seat.match.scheduled_start = timezone.now() - datetime.timedelta(hours=1)
    seat.match.save()

    assert helped(volunteer)
    assert "Withdraw</button>" not in _page(me, tour).content.decode()
    assert _post(me, tour).status_code == 302
    assert Person.objects.filter(pk=volunteer.pk).exists()
    assert MatchReferee.objects.filter(pk=seat.pk).exists()  # the seat stays


def test_a_cancelled_calendar_item_that_has_started_does_not_block_the_withdrawal(
    tour, volunteer, me
):
    from core.team_events.models import TeamEvent, TeamEventReferee

    start = timezone.now() - datetime.timedelta(hours=3)
    event = TeamEvent.objects.create(
        tournament=tour,
        name="Interviews",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
        status=TeamEvent.Status.CANCELLED,
    )
    TeamEventReferee.objects.create(teamevent=event, referee=volunteer.referee)

    assert helped(volunteer) == []
    assert _post(me, tour).status_code == 302
    assert not Person.objects.filter(pk=volunteer.pk).exists()


def test_a_person_the_organizers_added_cannot_withdraw_their_record_and_roles(tour):
    person = PersonFactory(
        tournament=tour, user=UserFactory(), status=Person.Status.APPROVED, applied_at=None
    )
    give_role(person, permission_role(tour, "soccer.committee"))
    client = Client()
    client.force_login(person.user)

    assert "Withdraw</button>" not in _page(client, tour).content.decode()
    assert _post(client, tour).status_code == 302

    assert Person.objects.filter(pk=person.pk).exists()
    assert RoleAssignment.objects.filter(person=person).exists()


def test_a_seat_on_a_cancelled_match_is_released_and_the_match_is_bumped(tour, volunteer, me):
    seat = _soccer_match(tour, volunteer.referee)
    match = seat.match
    match.status = Match.Status.CANCELLED
    match.save()
    version = Match.objects.get(pk=match.pk).version

    assert helped(volunteer) == []
    response = _post(me, tour)

    assert response.status_code == 302
    assert not Person.objects.filter(pk=volunteer.pk).exists()
    assert not MatchReferee.objects.filter(pk=seat.pk).exists()
    assert Match.objects.get(pk=match.pk).version == version + 1


def test_a_match_that_refuses_the_change_refuses_the_withdrawal_with_its_message(
    tour, volunteer, me, monkeypatch
):
    from soccer.referees import assignments

    _soccer_match(tour, volunteer.referee)

    def refuse(*args, **kwargs):
        raise assignments.AssignmentError("The match is locked.")

    monkeypatch.setattr(assignments, "remove_referee", refuse)

    response = _post(me, tour)

    assert response.status_code == 302
    assert Person.objects.filter(pk=volunteer.pk).exists()
    assert "The match is locked." in str(list(response.wsgi_request._messages))


def test_only_the_seats_on_calendar_items_still_to_come_are_released(tour, volunteer, me):
    from core.team_events.models import TeamEvent, TeamEventReferee

    start = timezone.now() + datetime.timedelta(days=1)
    event = TeamEvent.objects.create(
        tournament=tour, name="Later", starts_at=start, ends_at=start + datetime.timedelta(hours=1)
    )
    TeamEventReferee.objects.create(teamevent=event, referee=volunteer.referee)

    assert _post(me, tour).status_code == 302

    assert not Person.objects.filter(pk=volunteer.pk).exists()
    assert not TeamEventReferee.objects.filter(teamevent=event).exists()


def test_a_person_without_an_application_gets_nothing_to_withdraw(tour):
    client = Client()
    client.force_login(UserFactory())
    response = _post(client, tour)
    assert response.status_code == 302
    assert not Person.objects.filter(tournament=tour).exists()


def test_a_declined_person_cannot_withdraw_their_record(tour):
    person = PersonFactory(
        tournament=tour,
        user=UserFactory(),
        status=Person.Status.DECLINED,
        notes="Asked twice already.",
    )
    client = Client()
    client.force_login(person.user)

    assert "Withdraw</button>" not in _page(client, tour).content.decode()
    response = _post(client, tour)

    assert response.status_code == 302
    person.refresh_from_db()
    assert person.status == Person.Status.DECLINED
    assert person.notes == "Asked twice already."
    with pytest.raises(WithdrawRefused):
        withdraw(person)
    assert Person.objects.filter(pk=person.pk).exists()


def test_an_archived_tournament_refuses(tour, volunteer, me):
    tour.is_archived = True
    tour.save(update_fields=["is_archived"])
    assert _post(me, tour).status_code in (403, 404, 423)
    assert Person.objects.filter(pk=volunteer.pk).exists()


def test_somebody_else_cannot_withdraw_a_person(tour, volunteer):
    other = Client()
    other.force_login(UserFactory())
    _post(other, tour)
    assert Person.objects.filter(pk=volunteer.pk).exists()


# -- every table that points at a person or a referee is classified -------------------------------


def _tables_below(*roots):
    """Every model that points at one of ``roots`` (a foreign key, a one-to-one field or an
    automatic many-to-many table) or at a model that is deleted with them."""
    found, queue = set(), list(roots)
    while queue:
        model = queue.pop()
        for rel in model._meta.related_objects:
            if rel.many_to_many:
                continue  # its through table is the model that points here
            child = rel.related_model
            if child._meta.label not in found:
                found.add(child._meta.label)
                if child._meta.label in DELETED_ON_WITHDRAW:
                    queue.append(child)
    return found


def test_every_table_pointing_at_a_person_or_referee_is_classified():
    """A new table that points at a person or a referee must say whether withdrawing deletes it
    (``DELETED_ON_WITHDRAW``) or whether it is recorded work that blocks the withdrawal
    (``BLOCKS_WITHDRAWAL``): ``core.people.withdraw`` decides from these two lists."""
    person, referee = apps.get_model("core.Person"), apps.get_model("soccer.Referee")
    unclassified = _tables_below(person, referee) - DELETED_ON_WITHDRAW - BLOCKS_WITHDRAWAL
    assert not unclassified, (
        f"classify {sorted(unclassified)} in core/people/withdraw.py: deleted on withdraw, "
        "or blocks it"
    )
    # The lists name real models.
    for label in DELETED_ON_WITHDRAW | BLOCKS_WITHDRAWAL:
        assert apps.get_model(label)


def test_the_two_lists_do_not_overlap():
    assert not DELETED_ON_WITHDRAW & BLOCKS_WITHDRAWAL
