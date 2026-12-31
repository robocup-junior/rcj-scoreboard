"""On site (Shape 6, ``core.people.onsite``): check-in at a point once or each day, a warning
outside the stated times, one food voucher a day once checked in at the registration desk, the
page Check-in and what a league committee sees of it, no-shows and the reminders to check in,
the caterer's counts without names, dietary requirements for organizers only, and the default
check-in points a tournament copies."""

import datetime
import zoneinfo

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import trans_real

from core.forms.join import VolunteerForm as JoinForm
from core.models import JoinLink, OutboundEmail
from core.people import onsite
from core.people.accommodation import Ledger
from core.people.accommodation_models import AccommodationRequest
from core.people.applications import record_application
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember
from core.people.approvers import on_loc
from core.people.checkin_reminders import remind_due
from core.people.models import Person
from core.people.onsite import (
    DAY_NOT_STATED,
    OnsiteRefused,
    check_in,
    copy_site_points,
    desk_rows,
    late_ids,
    load_bundled,
    site_points,
)
from core.people.onsite_models import Checkin, CheckinPoint, NoShow, VoucherIssue
from core.people.todo import items as todo_items
from core.scopes import staff_snapshot
from core.setup.copy_tournament import copy_setup
from core.setup.todo import TodoContext
from core.team_events.models import TeamEvent, TeamEventReferee
from core.tests.factories import (
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
)
from core.tests.person_page_helpers import opened_page, person_url, post_person_page
from core.tests.retract_helpers import make_volunteer, signed_in, soccer_match
from core.tests.volunteer_form_helpers import TICK
from soccer.models import MatchReferee
from tests.helpers import make_caller, shown_rules

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    public_tournament.checkin_enabled = public_tournament.vouchers_enabled = True
    public_tournament.asks_dietary = True
    public_tournament.save()
    return public_tournament


@pytest.fixture
def volunteer(tour):
    return make_volunteer(tour)  # stated 09:00-11:00 on the first day only


@pytest.fixture
def host(tour):
    return signed_in(make_caller("host", tour))


def _day(tour, index):
    return tour.start_date + datetime.timedelta(days=index)


def _page(tour, name="onsite", **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


def _desk(client, tour, **data):
    response = client.post(_page(tour), data)
    return " ".join(str(m) for m in response.wsgi_request._messages)


def test_check_in_at_a_point_warnings_the_points_page_and_the_delete_guard(tour, volunteer, host):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    arrival = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    daily = CheckinPoint.objects.create(tournament=tour, name="Each day", daily=True)

    # a point checks in once, a daily point once each day
    check_in(arrival, volunteer, _day(tour, 0), None)
    with pytest.raises(OnsiteRefused, match="already"):
        check_in(arrival, volunteer, _day(tour, 1), None)
    for index in (0, 1):
        check_in(daily, volunteer, _day(tour, index), None)
    with pytest.raises(OnsiteRefused, match="already"):
        check_in(daily, volunteer, _day(tour, 1), None)
    assert arrival.checkins.count() == 1 and daily.checkins.count() == 2

    # a check-in outside the stated days is kept with a warning
    lunch = CheckinPoint.objects.create(tournament=tour, name="Lunch", daily=True)
    posted = {"action": "checkin", "person": volunteer.pk, "point": lunch.pk}
    assert DAY_NOT_STATED not in _desk(host, tour, **posted, day=_day(tour, 0).isoformat())
    assert DAY_NOT_STATED in _desk(host, tour, **posted, day=_day(tour, 1).isoformat())
    assert {c.day for c in Checkin.objects.filter(person=volunteer, point=lunch)} == {
        _day(tour, 0),
        _day(tour, 1),
    }

    # ... and outside the stated hours
    tz = zoneinfo.ZoneInfo(tour.timezone)

    def at(hour):
        return datetime.datetime.combine(tour.start_date, datetime.time(hour), tzinfo=tz)

    assert onsite.outside_stated(volunteer, tour.start_date, at(10)) == ""
    assert onsite.outside_stated(volunteer, tour.start_date, at(12)) == onsite.HOURS_OUTSIDE

    # a point with check-ins stays and keeps its days
    url = reverse("tournament:onsite_points", kwargs={"slug": tour.slug})

    def post(**data):
        return host.post(url, data, follow=True).content.decode()

    assert "has 1 check-in, so it stays" in post(action="delete", point=arrival.pk)
    prefix = f"p{arrival.pk}"
    moved = post(
        action="save", point=arrival.pk, **{f"{prefix}-name": "Arrival", f"{prefix}-daily": "on"}
    )
    assert "keeps its days" in moved
    assert "Saved the point Gate" in post(
        action="save", point=arrival.pk, **{f"{prefix}-name": "Gate"}
    )
    arrival.refresh_from_db()
    assert (arrival.name, arrival.daily) == ("Gate", False)

    # someone checked in cannot be deleted from the people page
    added = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    Checkin.objects.create(point=arrival, person=added, day=tour.start_date)
    url = reverse("tournament:person_delete", kwargs={"slug": tour.slug, "pk": added.pk})
    response = host.post(url, follow=True)
    assert "was checked in on site, so they cannot be deleted" in response.content.decode()
    assert Checkin.objects.filter(person=added).exists()


def test_vouchers_one_a_day_after_the_registration_desk_and_off_when_off(tour, volunteer, host):
    # check-in on, no registration point: no voucher
    """One shared world for several facets of one scenario; a world costs more than a check."""
    shown = host.get(_page(tour))
    _desk(host, tour, action="voucher", person=volunteer.pk)
    assert not VoucherIssue.objects.filter(person=volunteer).exists()
    assert not shown.context["rows"][0].voucher_offered

    # check-in off: one voucher a day
    tour.checkin_enabled = False
    tour.save(update_fields=["checkin_enabled"])
    shown = host.get(_page(tour))
    assert shown.context["rows"][0].voucher_offered
    posted = {"action": "voucher", "person": volunteer.pk, "day": _day(tour, 0).isoformat()}
    _desk(host, tour, **posted)
    assert "already" in _desk(host, tour, **posted)
    _desk(host, tour, **{**posted, "day": _day(tour, 1).isoformat()})
    assert VoucherIssue.objects.filter(person=volunteer).count() == 2

    # check-in on: the voucher comes after the registration desk, of the picked day
    tour.checkin_enabled = True
    tour.save(update_fields=["checkin_enabled"])
    guest = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    desk = CheckinPoint.objects.create(tournament=tour, name="Arrival", daily=True)
    lunch = CheckinPoint.objects.create(tournament=tour, name="Lunch", daily=True)
    training = CheckinPoint.objects.create(tournament=tour, name="Training", day=_day(tour, 0))
    day = _day(tour, 0).isoformat()
    _desk(host, tour, action="checkin", person=guest.pk, point=lunch.pk, day=day)
    assert "not checked in at Arrival" in _desk(
        host, tour, action="voucher", person=guest.pk, day=day
    )
    assert not VoucherIssue.objects.filter(person=guest).exists()
    _desk(host, tour, action="checkin", person=guest.pk, point=desk.pk, day=day)
    today = {r.person.pk: r for r in desk_rows(tour, [desk, lunch], _day(tour, 0), desk=desk)}
    tomorrow = {r.person.pk: r for r in desk_rows(tour, [desk], _day(tour, 1), desk=desk)}
    assert today[guest.pk].voucher_offered and not tomorrow[guest.pk].voucher_offered
    _desk(host, tour, action="voucher", person=guest.pk, day=day)
    assert VoucherIssue.objects.get(person=guest).day == _day(tour, 0)

    picked = _day(tour, 1).isoformat()
    shown = host.get(_page(tour), {"day": picked})
    assert shown.context["day_value"] == picked  # the voucher buttons post the picked day
    assert training not in shown.context["points"]  # it checks in on its own day only
    _desk(host, tour, action="checkin", person=guest.pk, point=desk.pk, day=picked)
    _desk(host, tour, action="voucher", person=guest.pk, day=picked)
    _desk(host, tour, action="checkin", person=guest.pk, point=training.pk, day=picked)
    assert {v.day for v in VoucherIssue.objects.filter(person=guest)} == {
        _day(tour, 0),
        _day(tour, 1),
    }
    assert Checkin.objects.get(point=training).day == _day(tour, 0)  # the point's own day

    # both off: the desk refuses
    tour.vouchers_enabled = tour.checkin_enabled = False
    tour.save()
    posted = {"person": volunteer.pk, "point": desk.pk}
    checkins = Checkin.objects.count()
    assert "Food vouchers are off" in _desk(host, tour, action="voucher", **posted)
    assert "Food vouchers are off" in _desk(host, tour, action="undo_voucher", **posted)
    assert "Pick a check-in point first" in _desk(host, tour, action="checkin", **posted)
    assert Checkin.objects.count() == checkins


def test_the_list_its_filters_and_who_is_offered_as_no_show_follow_the_day(
    tour, volunteer, host, django_assert_max_num_queries
):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    arrival = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    lunch = CheckinPoint.objects.create(tournament=tour, name="Lunch", daily=True)
    other = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    Checkin.objects.create(point=lunch, person=other, day=_day(tour, 0))

    # the address it had before
    moved = host.get(_page(tour, "people"), {"view": "onsite", "show": "arrived"})
    assert moved.url == _page(tour) + "?show=arrived"
    shown = host.get(_page(tour), {"day": _day(tour, 0).isoformat()})
    cells = {
        row.person.pk: [checkin is not None for _, checkin in row.cells]
        for row in shown.context["rows"]
    }
    assert cells == {volunteer.pk: [False, False], other.pk: [False, True]}
    picked = host.get(_page(tour), {"person": str(other.pk)})
    assert [row.person for row in picked.context["rows"]] == [other]

    # the filter links keep the picked day
    tour.vouchers_enabled = False
    tour.save()
    day = _day(tour, 1).isoformat()
    shown = host.get(_page(tour), {"day": day, "show": "not_arrived"})
    assert [row.person for row in shown.context["rows"]] == [volunteer]
    assert f"day={day}" in shown.context["state"].clear_url
    [chip] = shown.context["chips"]
    assert f"day={day}" in chip["remove_url"]
    assert host.get(_page(tour) + chip["remove_url"]).context["day_value"] == day

    # who never arrived is offered as no-show from the second day
    here = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    Checkin.objects.create(point=arrival, person=here, day=tour.start_date)
    fed = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    VoucherIssue.objects.create(person=fed, day=tour.start_date)  # collected a voucher: helped
    tz = zoneinfo.ZoneInfo(tour.timezone)

    def offered(day):
        now = datetime.datetime.combine(day, datetime.time(12), tzinfo=tz)
        rows = desk_rows(tour, [arrival], day, desk=arrival)
        return onsite.no_show_ids(tour, rows, now)

    assert offered(_day(tour, 0)) == set()
    with django_assert_max_num_queries(8):
        assert offered(_day(tour, 1)) == {volunteer.pk}
    assert Person.objects.filter(pk=volunteer.pk).exists()  # offered, never marked by itself


def _noon(tour, index, hour=12):
    tz = zoneinfo.ZoneInfo(tour.timezone)
    return datetime.datetime.combine(_day(tour, index), datetime.time(hour), tzinfo=tz)


def test_a_league_committee_checks_anyone_in_without_seeing_contact_details(tour, volunteer):
    CheckinPoint.objects.create(tournament=tour, name="Arrival")
    general = PersonFactory(
        tournament=tour, status=Person.Status.APPROVED, league_type="", email="general@example.org"
    )
    committee = signed_in(make_caller("rescue.committee", tour))
    shown = committee.get(_page(tour))
    assert general in [row.person for row in shown.context["rows"]]
    assert shown.context["nav_check_in"] and not shown.context["tabs"]
    assert general.email not in shown.content.decode()
    point = tour.checkin_points.get()
    _desk(committee, tour, action="checkin", person=general.pk, point=point.pk)
    _desk(committee, tour, action="voucher", person=general.pk)
    assert general.checkins.exists() and general.vouchers.exists()


def test_a_role_that_checks_in_opens_the_desk_alone(tour, volunteer):
    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    helper = PersonFactory(tournament=tour, user=UserFactory(), status=Person.Status.APPROVED)
    client = signed_in(helper.user)
    assert client.get(_page(tour)).status_code == 403
    desk = RoleFactory(tournament=tour, name="Registration desk", checks_in=True)
    helper.assignments.create(role=desk)
    shown = client.get(_page(tour))
    assert shown.context["nav_check_in"] and not shown.context["tabs"]
    assert volunteer.email not in shown.content.decode()
    _desk(client, tour, action="checkin", person=volunteer.pk, point=point.pk)
    assert volunteer.checkins.exists()
    assert client.get(_page(tour, "onsite_no_shows")).status_code == 403
    helper.status = Person.Status.WITHDRAWN
    helper.save()
    assert client.get(_page(tour)).status_code == 403


def test_the_organizers_get_a_to_do_for_who_should_have_arrived(tour, volunteer, monkeypatch):
    """``volunteer`` starts at 09:00 on the first day; ``open_ended`` stated no days."""
    open_ended = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    here = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    morning = _noon(tour, 0, 9) + datetime.timedelta(minutes=30)
    assert late_ids(tour, morning) == set(), "nobody was checked in yet"
    Checkin.objects.create(point=point, person=here, day=tour.start_date)
    assert late_ids(tour, morning - datetime.timedelta(minutes=1)) == set()
    assert late_ids(tour, morning) == {volunteer.pk}
    assert late_ids(tour, _noon(tour, 1)) == {volunteer.pk, open_ended.pk}

    monkeypatch.setattr("django.utils.timezone.now", lambda: _noon(tour, 1))
    organizer = make_caller("host", tour)
    ctx = TodoContext.load(
        tour, staff=staff_snapshot(organizer, tour), leagues=[], setup=False, user=organizer
    )
    [item] = [item for item in todo_items(ctx) if ":arrivals:" in item.key]
    assert item.title == "2 volunteers have not turned up"
    # signed in at that time: an earlier session has expired by then
    listed = signed_in(organizer).get(item.url).context["rows"]
    assert {row.person for row in listed} == {volunteer, open_ended}


def test_a_no_show_keeps_the_application_and_can_be_undone(tour, volunteer, host, monkeypatch):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    seat = soccer_match(tour, volunteer.referee)
    roles = set(volunteer.assignments.values_list("role", flat=True))
    url = _page(tour, "onsite_no_show", pk=volunteer.pk)
    form = {"told_us": "no", "reason": "Ill"}
    tour.approval_mode = "international"
    tour.save()
    group = ApprovalGroup.objects.create(tournament=tour, name="LOC", region="KOR")
    ApprovalGroupMember.objects.create(group=group, user=volunteer.user)
    assert on_loc(volunteer.user, tour)
    night = _day(tour, 0).isoformat()
    bed = AccommodationRequest.objects.create(
        person=volunteer, answer="needed", state="confirmed", confirmed_nights=[night]
    )
    tour.accommodation_enabled = True
    tour.save()

    # not before the day after their first day, nor without a reason
    monkeypatch.setattr(onsite, "local_today", lambda *_: _day(tour, 0))
    host.post(url, form)
    monkeypatch.setattr(onsite, "local_today", lambda *_: _day(tour, 1))
    host.post(url, {**form, "reason": ""})
    assert not NoShow.objects.exists()

    # that they were planned for something since does not count as having come
    start = timezone.now() - datetime.timedelta(hours=2)
    event = TeamEvent.objects.create(
        tournament=tour, name="Shift", starts_at=start, ends_at=start + datetime.timedelta(hours=1)
    )
    TeamEventReferee.objects.create(teamevent=event, referee=volunteer.referee)
    host.post(url, form)
    volunteer.refresh_from_db()
    row = volunteer.no_show
    assert (volunteer.status, row.reason, row.told_us) == (Person.Status.WITHDRAWN, "Ill", False)
    assert not volunteer.assignments.exists()
    # the bed stays theirs until somebody frees it
    beds = _page(tour, "accommodation")
    [kept] = host.get(beds).context["rows"]
    assert kept["request"] == bed and kept["left"] and not kept["can_change"]
    assert sum(Ledger(tour).total.values()) == 1
    host.post(beds, {"action": "free", "request": bed.pk, "token": kept["token"]})
    assert not AccommodationRequest.objects.exists()
    assert not MatchReferee.objects.filter(pk=seat.pk).exists()
    assert not TeamEventReferee.objects.filter(teamevent=event).exists()
    assert [r.person for r in host.get(_page(tour, "onsite_no_shows")).context["rows"]] == [
        volunteer
    ]

    assert row.had_account and not on_loc(volunteer.user, tour)

    host.post(_page(tour, "onsite_no_shows"), {"no_show": row.pk})
    volunteer.refresh_from_db()
    assert volunteer.status == Person.Status.APPROVED and not on_loc(volunteer.user, tour)
    assert set(volunteer.assignments.values_list("role", flat=True)) == roles
    assert not NoShow.objects.exists()

    # who was checked in cannot be marked
    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    check_in(point, volunteer, _day(tour, 0), None)
    host.post(url, form)
    assert not NoShow.objects.exists()


def test_undoing_the_no_show_of_someone_accepted_again_only_deletes_it(tour, volunteer, host):
    role = volunteer.assignments.first().role
    volunteer.assignments.all().delete()
    row = NoShow.objects.create(
        person=volunteer, reason="Ill", told_us=True, role_ids=[role.pk], had_account=True
    )
    page = _page(tour, "onsite_no_shows")
    assert f'name="no_show" value="{row.pk}"' in host.get(page).content.decode()
    host.post(page, {"no_show": row.pk})
    volunteer.refresh_from_db()
    assert not NoShow.objects.exists()
    assert volunteer.status == Person.Status.APPROVED and not volunteer.assignments.exists()


@pytest.mark.parametrize(
    ("stated", "first"),
    [((), 0), ((1,), 1), ((-2, 1), -2), ((-9,), 0), ((-9, 1), 1), ((9,), 9)],
)
def test_the_first_day_counts_set_up_and_tear_down(tour, stated, first):
    tour.availability_days_before = 3
    picks = {_day(tour, index): None for index in stated}
    assert onsite.first_day(tour, picks) == _day(tour, first)


def test_the_desk_checks_in_on_set_up_and_tear_down_days(tour, volunteer, host):
    tour.availability_days_before = tour.availability_days_after = 1
    tour.save()
    point = CheckinPoint.objects.create(tournament=tour, name="Gate", daily=True)
    last = (tour.end_date - tour.start_date).days
    days = [_day(tour, -1), _day(tour, last + 1)]
    for day in (_day(tour, -2), *days):  # the first is no day of the desk
        shown = host.get(_page(tour), {"day": day.isoformat()}).context["day"]
        assert (shown == day) == (day in days)
    for day in days:
        send = {"action": "checkin", "person": volunteer.pk, "point": point.pk}
        _desk(host, tour, **send, day=day.isoformat())
    assert sorted(volunteer.checkins.values_list("day", flat=True)) == days


def test_the_reminders_to_check_in_go_out_once_to_who_still_has_to(tour, volunteer):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    tour.checkin_reminder_at = datetime.time(8)
    tour.save()
    PersonFactory(tournament=tour, status=Person.Status.APPROVED)  # stated no days
    assert remind_due(tour, _noon(tour, -1)) == 0  # no check-in point yet
    desk = CheckinPoint.objects.create(tournament=tour, name="Gate", daily=True)

    assert remind_due(tour, _noon(tour, -1, 8)) == 0  # too early in the day
    assert remind_due(tour, _noon(tour, -1)) == 1
    assert remind_due(tour, _noon(tour, -1)) == 0
    mail = OutboundEmail.objects.get()
    assert "Gate" in mail.html_body and f"09:00 ({tour.timezone})" in mail.html_body

    # they help 09:00-11:00: not before their start, nor once their hours are over
    assert [remind_due(tour, _noon(tour, 0, hour)) for hour in (8, 9, 12)] == [0, 0, 0]
    checkin = Checkin.objects.create(point=desk, person=volunteer, day=_day(tour, 0))
    assert remind_due(tour, _noon(tour, 0, 10)) == 0
    checkin.delete()
    other = CheckinPoint.objects.create(tournament=tour, name="Lunch")  # not the desk, yet here
    checkin = Checkin.objects.create(point=other, person=volunteer, day=_day(tour, 0))
    assert remind_due(tour, _noon(tour, 0, 10)) == 0
    checkin.delete()
    assert [remind_due(tour, _noon(tour, 0, 10)) for _ in range(2)] == [1, 0]
    assert remind_due(tour, _noon(tour, 1, 10)) == 0  # not one of their days

    # a set-up day counts like the tournament's own
    tour.availability_days_before = 2
    tour.save()
    start = _noon(tour, -2)
    volunteer.availability.create(starts_at=start, ends_at=start + datetime.timedelta(hours=2))
    OutboundEmail.objects.all().delete()
    assert [remind_due(tour, _noon(tour, index, 13)) for index in (-4, -3, -2)] == [0, 1, 1]


@pytest.mark.parametrize("off", ["checkin_enabled", "checkin_reminder_before"])
def test_no_reminder_of_tomorrow_when_it_or_check_in_is_off(tour, volunteer, off):
    CheckinPoint.objects.create(tournament=tour, name="Gate")
    setattr(tour, off, False)
    assert remind_due(tour, _noon(tour, -1)) == 0


def test_dietary_requirements_for_the_caterer_organizers_and_the_volunteer(tour, volunteer, client):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    volunteer.dietary = ["vegan"]
    volunteer.save(update_fields=["dietary"])
    committee = signed_in(make_caller("rescue.committee", tour))
    host = signed_in(make_caller("host", tour))

    # only who manages all volunteers sees and changes dietary requirements
    assert 'name="dietary"' not in committee.get(person_url(tour, volunteer)).content.decode()
    post_person_page(committee, tour, volunteer, dietary=["halal"])
    volunteer.refresh_from_db()
    assert volunteer.dietary == ["vegan"]
    assert 'name="dietary"' in host.get(person_url(tour, volunteer)).content.decode()
    post_person_page(host, tour, volunteer, dietary=["halal"])
    volunteer.refresh_from_db()
    # The box still said "Vegan": a tick taken away without the script decides.
    assert (volunteer.dietary, volunteer.dietary_note) == (["halal"], "")

    # enabling the questions does not clear answers on a page opened before
    volunteer.dietary, volunteer.dietary_note = ["vegan"], "No nuts"
    volunteer.save(update_fields=["dietary", "dietary_note"])
    tour.asks_dietary = False
    tour.save(update_fields=["asks_dietary"])
    page = opened_page(host, tour, volunteer, languages=["de"])
    tour.asks_dietary = True
    tour.save(update_fields=["asks_dietary"])
    assert host.post(person_url(tour, volunteer), page).status_code == 302
    volunteer.refresh_from_db()
    assert (volunteer.languages, volunteer.dietary, volunteer.dietary_note) == (
        "de",
        ["vegan"],
        "No nuts",
    )
    # Clearing every choice omits the multi-select, but the note is still submitted.
    assert post_person_page(host, tour, volunteer, dietary_note="").status_code == 302
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == ([], "")

    # an approved volunteer can clear their own answers; a section left out keeps them
    volunteer.dietary, volunteer.dietary_note = ["vegan"], "No nuts"
    volunteer.save(update_fields=["dietary", "dietary_note"])
    send = {"first_name": volunteer.first_name, "last_name": volunteer.last_name}
    record_application(tour, volunteer.user, details={"languages": "de"}, **send)
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == (["vegan"], "No nuts")  # section omitted
    record_application(tour, volunteer.user, details={"dietary": [], "dietary_note": ""}, **send)
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == ([], "")

    # the join form starts from an approved volunteer's answers
    applicant = make_applicant(
        tournament=tour, user=UserFactory(), status="approved", referee=False
    )
    applicant.dietary, applicant.dietary_note = ["vegan"], "no nuts"
    applicant.save()
    link = JoinLink.create_for(tour, label="Helpers")
    client.force_login(applicant.user)
    response = client.get(reverse("core:join_code", args=[link.code]))
    assert response.status_code == 200, response.get("Location")
    form = response.context["form"]
    assert (form.initial["dietary"], form.initial["dietary_note"]) == (["vegan"], "Vegan, no nuts")
    applicant.dietary, applicant.dietary_note = [], ""
    applicant.save()

    # the caterer gets counts and notes without names (accepted people only)
    approved = Person.objects.filter(tournament=tour, status=Person.Status.APPROVED).count()
    for name, diet, note in [
        ("Adalbert", ["vegan"], "No nuts"),
        ("Beatrice", ["vegan", "halal"], "No nuts, no Mushrooms"),
        ("Dee", [], "no nuts"),
    ]:
        PersonFactory(
            tournament=tour,
            first_name=name,
            status=Person.Status.APPROVED,
            dietary=diet,
            dietary_note=note,
            other_limitations="Needs a ramp",
        )
    PersonFactory(
        tournament=tour, first_name="Cy", status=Person.Status.APPLIED, dietary=["kosher"]
    )  # not accepted
    response = host.get(reverse("tournament:onsite_catering", kwargs={"slug": tour.slug}))
    html = response.content.decode()
    assert response.context["counts"] == [("Vegan", 2), ("Halal", 1)]
    assert response.context["own"] == [("No nuts", 2), ("No nuts, no Mushrooms", 1)]
    assert (response.context["stated"], response.context["total"]) == (3, approved + 3)
    assert not any(word in html for word in ("Adalbert", "Beatrice", "Kosher", "ramp"))


def test_a_saved_own_entry_that_names_an_unticked_requirement_stays_in_the_text_box(tour):
    person = make_applicant(tournament=tour, dietary=["halal"], dietary_note="Vegan, no nuts")
    initial = {"dietary": person.dietary, "dietary_note": person.dietary_note}
    form = JoinForm(tournament=tour, join_link=JoinLink.create_for(tour), initial=initial)
    assert form.initial["dietary_note"] == "Halal, Vegan, no nuts"


@pytest.mark.parametrize(
    ("ticked", "text", "dietary", "own"),
    [
        (["vegan"], "Vegan, No mushrooms", ["vegan"], "No mushrooms"),
        ([], "no PORK,  halal ,, no mushrooms\nNo Mushrooms", ["no_pork", "halal"], "no mushrooms"),
        (["kosher"], "", ["kosher"], ""),
        ([], "", [], ""),
        ([], "x" * 201, None, None),
    ],
)
def test_the_dietary_text_box_ticks_what_it_names_and_keeps_the_rest(
    tour, ticked, text, dietary, own
):
    data = {**TICK, "first_name": "G", "last_name": "H", "dietary": ticked, "dietary_note": text}
    form = JoinForm(
        {**data, "other_limitations": "Hard of hearing"},
        tournament=tour,
        join_link=JoinLink.create_for(tour),
    )
    if dietary is None:
        assert not form.is_valid() and list(form.errors) == ["dietary_note"]
        return
    assert form.is_valid(), form.errors
    details = form.details()
    assert (details["dietary"], details["dietary_note"]) == (dietary, own)
    assert details["other_limitations"] == "Hard of hearing"


def test_a_german_reader_may_name_a_requirement_in_german_or_english(tour, monkeypatch):
    german = trans_real.translation("de")._catalog._catalogs[0]
    monkeypatch.setitem(german, "Vegetarian", "Vegetarisch")
    data = {**TICK, "first_name": "G", "last_name": "H", "dietary_note": "Vegetarisch, Gluten-free"}
    with translation.override("de"):
        form = JoinForm(data, tournament=tour, join_link=JoinLink.create_for(tour))
        assert form.is_valid(), form.errors
    assert form.details()["dietary"] == ["vegetarian", "gluten_free"]


def test_the_sites_points_are_copied_once_and_a_copied_setup_has_nobody_checked_in(
    public_tournament,
):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    host = signed_in(make_caller("host", public_tournament))
    kwargs = {"slug": public_tournament.slug}
    shown = shown_rules(host.get(reverse("tournament:applications_settings", kwargs=kwargs)))
    host.post(
        reverse("tournament:applications_rules", kwargs=kwargs), {**shown, "checkin_enabled": "on"}
    )
    names = list(public_tournament.checkin_points.values_list("name", flat=True))
    assert names == list(site_points().values_list("name", flat=True)) and names
    original = site_points().get(name=names[0])
    original.name = "Gate"
    original.save()  # the copy keeps its own name
    assert copy_site_points(public_tournament) == 0
    assert public_tournament.checkin_points.filter(name=names[0], source__name="Gate").exists()

    # an older join form does not supply the new detail fields
    public_tournament.tshirts_enabled = True
    older = JoinForm(
        {**TICK, "first_name": "G", "last_name": "H"},
        tournament=public_tournament,
        join_link=JoinLink.create_for(public_tournament),
    )
    assert older.is_valid(), older.errors
    assert {"dietary", "dietary_note", "tshirt_size"}.isdisjoint(older.details())

    # a copied setup has the points, not the check-ins
    person = PersonFactory(tournament=public_tournament, status=Person.Status.APPROVED)
    point = CheckinPoint.objects.create(
        tournament=public_tournament,
        name="Training",
        day=public_tournament.start_date + datetime.timedelta(days=2),
    )
    Checkin.objects.create(point=point, person=person, day=point.day)
    target = TournamentFactory(
        slug="next", start_date=public_tournament.start_date, end_date=public_tournament.start_date
    )
    copy_setup(public_tournament, target)
    copied = target.checkin_points.get(name="Training")
    assert copied.day is None  # its day is not in the target
    assert not copied.checkins.exists()

    # the database deletes on-site rows with the person, for the previous release
    VoucherIssue.objects.create(person=person, day=public_tournament.start_date)
    with connection.cursor() as cursor:  # no Django collector, as the previous release deletes
        cursor.execute("DELETE FROM core_person WHERE id = %s", [person.pk])
    assert not Checkin.objects.exists()
    assert not VoucherIssue.objects.exists()


def test_a_default_another_request_added_meanwhile_is_skipped(monkeypatch):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    CheckinPoint.objects.create(name="Arrival")  # added after this request read the list
    monkeypatch.setattr(onsite, "site_points", CheckinPoint.objects.none)

    assert load_bundled() == 2
    assert sorted(CheckinPoint.objects.values_list("name", flat=True)) == [
        "Arrival",
        "Each day",
        "Referee training",
    ]
