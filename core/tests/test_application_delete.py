"""The organizers delete an application (``core.people.retract.delete_application``): before any
recorded work everything of the person's goes, their future seats are freed and a marker keeps
name, e-mail, kind and reason; afterwards the organizer is told why not. Nobody else deletes."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import ApplicationMarker
from core.people.models import Person, RoleAssignment
from core.people.retract import (
    RetractRefused,
    delete_application,
    helped,
)
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    StageFactory,
    TeamFactory,
)
from core.tests.retract_helpers import make_volunteer, signed_in, soccer_match
from documents.tests.factories import ReviewFactory, SubmissionFactory
from interviews.models import InterviewScore
from interviews.tests.factories import InterviewFactory
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match, MatchReferee, Referee
from soccer.tests.factories import MatchFactory, report_match
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    return public_tournament


@pytest.fixture
def volunteer(tour):
    return make_volunteer(tour)


@pytest.fixture
def host(tour):
    return signed_in(make_caller("host", tour))


def _url(tour, person):
    return reverse("tournament:application_delete", kwargs={"slug": tour.slug, "pk": person.pk})


def _delete(client, tour, person, kind="retracted", reason=""):
    return client.post(_url(tour, person), {"kind": kind, "reason": reason})


def _messages(response) -> str:
    return " ".join(str(m) for m in response.wsgi_request._messages)


# -- before any recorded work -------------------------------------------------------------------


# -- recorded work blocks it ----------------------------------------------------------------------


def _played_match(tour, volunteer):
    soccer_match(tour, volunteer.referee, status=Match.Status.COMPLETED)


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


def _checked_in(tour, volunteer):
    from core.people.onsite_models import Checkin, CheckinPoint

    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    Checkin.objects.create(point=point, person=volunteer, day=tour.start_date)


def _collected_a_voucher(tour, volunteer):
    from core.people.onsite_models import VoucherIssue

    VoucherIssue.objects.create(person=volunteer, day=tour.start_date)


# The default run keeps one kind of work per area; the sweep tier has the rest of the table.
_sweep = pytest.mark.sweep


@pytest.mark.parametrize(
    "work",
    [
        _played_match,
        pytest.param(_ran_a_calendar_item, marks=_sweep),
        _judged_run,
        pytest.param(_marked_a_no_show, marks=_sweep),
        pytest.param(_submitted_review, marks=_sweep),
        pytest.param(_scored_interview, marks=_sweep),
        pytest.param(_inspected, marks=_sweep),
        pytest.param(_entered_a_result, marks=_sweep),
        _checked_in,
        pytest.param(_collected_a_voucher, marks=_sweep),
    ],
)
def test_recorded_work_refuses_the_deletion_with_the_reason(tour, volunteer, host, work):
    work(tour, volunteer)

    assert helped(volunteer)
    assert "has already helped" in host.get(_url(tour, volunteer)).content.decode()
    response = _delete(host, tour, volunteer)

    assert response.status_code == 302
    assert f"{volunteer.full_name} has already helped at this tournament" in _messages(response)
    assert Person.objects.filter(pk=volunteer.pk).exists()
    assert Referee.objects.filter(person=volunteer).exists()
    assert RoleAssignment.objects.filter(person=volunteer).exists()
    assert not ApplicationMarker.objects.exists()
    with pytest.raises(RetractRefused):
        delete_application(volunteer, kind="retracted", reason="", by=None)


def test_seats_are_released_and_a_match_that_refuses_refuses_the_deletion(
    tour, volunteer, host, monkeypatch
):
    from core.team_events.models import TeamEvent, TeamEventReferee
    from soccer.referees import assignments

    # A seat on a match that refuses the change refuses the deletion with its message.
    soccer_match(tour, volunteer.referee)

    def refuse(*args, **kwargs):
        raise assignments.AssignmentError("The match is locked.")

    with monkeypatch.context() as patch:
        patch.setattr(assignments, "remove_referee", refuse)
        response = _delete(host, tour, volunteer)
    assert response.status_code == 302
    assert Person.objects.filter(pk=volunteer.pk).exists()
    assert "The match is locked." in _messages(response)
    assert not ApplicationMarker.objects.exists()

    # A seat on a cancelled match is released and the match is bumped; only the seats on
    # calendar items still to come are released.
    seat = MatchReferee.objects.get(referee=volunteer.referee)
    match = seat.match
    match.status = Match.Status.CANCELLED
    match.save()
    version = Match.objects.get(pk=match.pk).version
    start = timezone.now() + datetime.timedelta(days=1)
    event = TeamEvent.objects.create(
        tournament=tour, name="Later", starts_at=start, ends_at=start + datetime.timedelta(hours=1)
    )
    TeamEventReferee.objects.create(teamevent=event, referee=volunteer.referee)

    assert _delete(host, tour, volunteer).status_code == 302
    assert not Person.objects.filter(pk=volunteer.pk).exists()
    assert not MatchReferee.objects.filter(pk=seat.pk).exists()
    assert Match.objects.get(pk=match.pk).version == version + 1
    assert not TeamEventReferee.objects.filter(teamevent=event).exists()


# -- the marker, on a later application -----------------------------------------------------------


# -- every table that points at a person or a referee is classified -------------------------------


# -- Everyone's row Delete --------------------------------------------------------------------------


def _row_delete_url(tour, person):
    return reverse("tournament:person_delete", kwargs={"slug": tour.slug, "pk": person.pk})


def test_the_row_delete_of_an_added_person_stays_a_plain_delete(tour, host):
    person = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    listed = host.get(reverse("tournament:people", kwargs={"slug": tour.slug})).content.decode()
    assert _row_delete_url(tour, person) in listed

    response = host.post(_row_delete_url(tour, person))

    assert response.status_code == 302
    assert not Person.objects.filter(pk=person.pk).exists()
    assert not ApplicationMarker.objects.exists()
