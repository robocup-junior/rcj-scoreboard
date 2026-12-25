"""The organizers delete an application (``core.people.retract.delete_application``): before any
recorded work everything of the person's goes, their future seats are freed and a marker keeps
name, e-mail, kind and reason; afterwards the organizer is told why not. Nobody else deletes."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.apps import apps
from django.urls import reverse
from django.utils import timezone

from core.models import ApplicationMarker, PendingToast, User
from core.people.models import Person, PersonAvailability, RoleAssignment
from core.people.retract import (
    DELETED_WITH_APPLICATION,
    RetractRefused,
    delete_application,
    helped,
)
from core.people.service import give_role, permission_role
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.person_page_helpers import person_url
from core.tests.retract_helpers import make_volunteer, signed_in, soccer_match
from documents.models import Review, ReviewOffer
from documents.tests.factories import ReviewFactory, SubmissionFactory
from interviews.models import InterviewAssignment, InterviewScore
from interviews.tests.factories import InterviewFactory
from rescue.models import RescueRun, RunPerson
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match, MatchReferee, Referee, RefereeLeagueEligibility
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


@pytest.mark.sweep
def test_deleting_removes_everything_frees_the_seats_and_records_the_marker(tour, volunteer, host):
    kind, verb = "retracted", "Retracted an application"
    user, referee = volunteer.user, volunteer.referee
    volunteer.email = "Mixed.Case@Example.org"
    volunteer.save(update_fields=["email"])
    seat = soccer_match(tour, referee)
    rescue_league = LeagueFactory(tournament=tour, league_type="rescue")
    run = RescueRunFactory(stage=StageFactory(league=rescue_league, league_app="rescue"))
    RunPerson.objects.create(run=run, user=user, role="rescue.judge")
    submission = SubmissionFactory(team=TeamFactory(league=rescue_league))
    draft = ReviewFactory(submission=submission, reviewer=user)
    interview = InterviewFactory(league=rescue_league)
    InterviewAssignment.objects.create(interview=interview, team=submission.team, interviewer=user)

    volunteer.retraction_requested_at = timezone.now()
    volunteer.retraction_reason = "My flight was cancelled."
    volunteer.save()
    pk = volunteer.pk
    page = host.get(_url(tour, volunteer)).content.decode()
    assert "This cannot be undone." in page and "Did not show up" in page
    assert "My flight was cancelled." in page  # the form starts from the volunteer's reason
    response = _delete(host, tour, volunteer, kind=kind, reason="  Found another event.  ")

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

    marker = ApplicationMarker.objects.get()
    recorded = {
        "tournament_id": tour.pk,
        "first_name": volunteer.first_name,
        "last_name": volunteer.last_name,
        "email": "mixed.case@example.org",
        "kind": kind,
        "reason": "Found another event.",
        "recorded_by_id": response.wsgi_request.user.pk,
    }
    assert {name: getattr(marker, name) for name in recorded} == recorded
    assert marker.verb == verb
    assert PendingToast.objects.filter(recipient=user, text__contains="deleted your").exists()
    # The deletion is in the audit log with the organizer.
    entry = LogEntry.objects.filter(
        object_pk=str(pk), action=LogEntry.Action.DELETE, content_type__model="person"
    ).get()
    assert entry.additional_data["tournament_id"] == tour.pk
    assert entry.additional_data["reason"] == "an organizer deleted the application"
    logged = LogEntry.objects.filter(content_type__model="applicationmarker").get()
    assert logged.actor_id == entry.actor_id is not None


@pytest.mark.sweep
def test_only_organizers_delete_an_application(tour, volunteer):
    for kind in ("soccer.committee", "volunteer"):
        caller = volunteer.user if kind == "volunteer" else make_caller(kind, tour)
        client = signed_in(caller)
        assert client.get(_url(tour, volunteer)).status_code in (403, 404), kind
        assert _delete(client, tour, volunteer).status_code in (403, 404), kind
        assert Person.objects.filter(pk=volunteer.pk).exists()
        assert not ApplicationMarker.objects.exists()
        if kind != "volunteer":
            page = client.get(person_url(tour, volunteer)).content.decode()
            assert "Delete application" not in page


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


@pytest.mark.sweep
def test_a_seat_is_helping_once_its_match_has_started_a_cancelled_item_is_not(tour, host):
    from core.team_events.models import TeamEvent, TeamEventReferee

    started = make_volunteer(tour)
    seat = soccer_match(tour, started.referee)
    seat.match.scheduled_start = timezone.now() - datetime.timedelta(hours=1)
    seat.match.save()
    assert helped(started)
    assert _delete(host, tour, started).status_code == 302
    assert Person.objects.filter(pk=started.pk).exists()
    assert MatchReferee.objects.filter(pk=seat.pk).exists()  # the seat stays

    cancelled = make_volunteer(tour)
    start = timezone.now() - datetime.timedelta(hours=3)
    event = TeamEvent.objects.create(
        tournament=tour,
        name="Interviews",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
        status=TeamEvent.Status.CANCELLED,
    )
    TeamEventReferee.objects.create(teamevent=event, referee=cancelled.referee)
    assert helped(cancelled) == []
    assert _delete(host, tour, cancelled).status_code == 302
    assert not Person.objects.filter(pk=cancelled.pk).exists()


@pytest.mark.sweep
def test_a_person_the_organizers_added_or_declined_is_not_an_application_to_delete(tour):
    host = signed_in(make_caller("host", tour))
    for status in (Person.Status.APPROVED, Person.Status.DECLINED):
        person = PersonFactory(
            tournament=tour,
            user=UserFactory(),
            status=status,
            applied_at=None if status == Person.Status.APPROVED else timezone.now(),
        )
        if status == Person.Status.APPROVED:  # added by the organizers, with a role
            give_role(person, permission_role(tour, "soccer.committee"))

        assert "Delete application" not in host.get(person_url(tour, person)).content.decode()
        _delete(host, tour, person)

        assert Person.objects.filter(pk=person.pk).exists(), status
        assert not ApplicationMarker.objects.exists()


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


@pytest.mark.sweep
def test_an_archived_tournament_refuses(tour, volunteer, host):
    tour.is_archived = True
    tour.save(update_fields=["is_archived"])
    assert _delete(host, tour, volunteer).status_code in (403, 404, 423)
    assert Person.objects.filter(pk=volunteer.pk).exists()


# -- the marker, on a later application -----------------------------------------------------------


def _reapply(tournament, user, email):
    return PersonFactory(
        tournament=tournament,
        user=user,
        email=email,
        status=Person.Status.APPLIED,
        applied_at=timezone.now(),
        league_type="soccer",
    )


@pytest.mark.sweep
def test_organizers_see_the_marker_on_a_later_application_by_email_or_account_in_its_tournament(
    tour, volunteer
):
    host = signed_in(make_caller("host", tour))
    email, user = volunteer.email, volunteer.user
    _delete(host, tour, volunteer, kind="no_show", reason="Never came to the field.")
    again = _reapply(tour, user, email.upper())

    page = host.get(person_url(tour, again)).content.decode()
    assert "Did not show up on" in page and "Never came to the field." in page
    listed = host.get(reverse("tournament:applications", kwargs={"slug": tour.slug}))
    assert "Did not show up on" in listed.content.decode()

    chair = signed_in(make_caller("soccer.committee", tour))
    response = chair.get(person_url(tour, again))
    assert response.status_code == 200
    assert "Did not show up on" not in response.content.decode()

    # A re-application without its own e-mail shows the marker by the account.
    second = make_volunteer(tour)
    _delete(host, tour, second, kind="no_show")
    _reapply(tour, second.user, "")
    listed = host.get(reverse("tournament:applications", kwargs={"slug": tour.slug}))
    assert listed.content.decode().count("Did not show up on") == 2

    # The marker stays in its tournament.
    other = TournamentFactory(is_public=True)
    _reapply(other, user, email)
    other_host = signed_in(make_caller("host", other))
    listed = other_host.get(reverse("tournament:applications", kwargs={"slug": other.slug}))
    assert "Did not show up on" not in listed.content.decode()


@pytest.mark.sweep
def test_the_collector_labels_name_the_models_it_would_null_out(tour):
    from django.db.models.deletion import Collector

    from core.people.retract import _labels

    decider = UserFactory()
    PersonFactory(tournament=tour, decided_by=decider)
    collector = Collector(using="default")
    collector.collect([decider])

    assert collector.field_updates
    assert "core.Person" in _labels(collector)


# -- every table that points at a person or a referee is classified -------------------------------


#: Tables that point at a person or a referee and that BLOCK the deletion: recorded work.
#: ``soccer.MatchReferee`` is the referee's seat on a match: seats on matches not played (a
#: cancelled one too) are released first, one on a played match stays and the collector refuses
#: (it is ``PROTECT``). For a check-in on site and a collected food voucher ``helped`` refuses
#: first, the collector would too.
BLOCKS_DELETION = frozenset({"soccer.MatchReferee", "core.Checkin", "core.VoucherIssue"})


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
                if child._meta.label in DELETED_WITH_APPLICATION:
                    queue.append(child)
    return found


@pytest.mark.sweep
def test_every_table_pointing_at_a_person_or_referee_is_classified():
    """A new table that points at a person or a referee must say whether deleting an application
    deletes it (``DELETED_WITH_APPLICATION``) or whether it is recorded work that blocks the
    deletion (``BLOCKS_DELETION``)."""
    person, referee = apps.get_model("core.Person"), apps.get_model("soccer.Referee")
    unclassified = _tables_below(person, referee) - DELETED_WITH_APPLICATION - BLOCKS_DELETION
    assert not unclassified, (
        f"classify {sorted(unclassified)}: deleted with the application "
        "(core/people/retract.py), or blocks it (BLOCKS_DELETION)"
    )
    for label in DELETED_WITH_APPLICATION | BLOCKS_DELETION:
        assert apps.get_model(label)


@pytest.mark.sweep
def test_the_two_lists_do_not_overlap():
    assert not DELETED_WITH_APPLICATION & BLOCKS_DELETION


# -- Everyone's row Delete --------------------------------------------------------------------------


def _row_delete_url(tour, person):
    return reverse("tournament:person_delete", kwargs={"slug": tour.slug, "pk": person.pk})


@pytest.mark.sweep
def test_the_row_delete_of_an_applicant_ends_in_delete_application(tour, volunteer, host):
    listed = host.get(reverse("tournament:people", kwargs={"slug": tour.slug})).content.decode()
    assert _row_delete_url(tour, volunteer) in listed  # the view sends an applicant on

    for method in (host.get, host.post):
        response = method(_row_delete_url(tour, volunteer))
        assert response.status_code == 302 and response.url == _url(tour, volunteer)
    assert Person.objects.filter(pk=volunteer.pk).exists()  # the plain delete did not run

    response = host.post(response.url, {"kind": "retracted", "reason": ""})
    assert response.status_code == 302
    assert not Person.objects.filter(pk=volunteer.pk).exists()
    assert ApplicationMarker.objects.get().email == volunteer.email.lower()


def test_the_row_delete_of_an_added_person_stays_a_plain_delete(tour, host):
    person = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    listed = host.get(reverse("tournament:people", kwargs={"slug": tour.slug})).content.decode()
    assert _row_delete_url(tour, person) in listed

    response = host.post(_row_delete_url(tour, person))

    assert response.status_code == 302
    assert not Person.objects.filter(pk=person.pk).exists()
    assert not ApplicationMarker.objects.exists()
