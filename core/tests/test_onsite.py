"""On site (Shape 6, ``core.people.onsite``): check-in at a point once or each day, a warning
outside the stated times, one food voucher a day once checked in at the registration desk, the
desk as Everyone's On site layout, "Did not show up" offered from the second day,
the caterer's counts without names, dietary requirements for organizers only, and the default
check-in points a tournament copies."""

import datetime
import zoneinfo
from unittest import mock

import pytest
from django.db import connection
from django.utils import timezone

from core.forms.join import ApplicationForm
from core.models import JoinLink
from core.people import onsite
from core.people.applications import record_application
from core.people.models import Person
from core.people.onsite import (
    DAY_NOT_STATED,
    OnsiteRefused,
    check_in,
    copy_site_points,
    desk_rows,
    load_bundled,
    site_points,
)
from core.people.onsite_models import Checkin, CheckinPoint, VoucherIssue
from core.setup.copy_tournament import copy_setup
from core.tests.factories import PersonFactory, TournamentFactory, UserFactory, make_applicant
from core.tests.person_page_helpers import opened_page, person_url, post_person_page
from core.tests.retract_helpers import make_volunteer, signed_in
from core.tests.volunteer_form_helpers import TICK
from tests.helpers import at, change, make_caller, shown_rules, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    change(public_tournament, checkin_enabled=True, vouchers_enabled=True, asks_dietary=True)
    return public_tournament


@pytest.fixture
def volunteer(tour):
    return make_volunteer(tour)  # stated 09:00-11:00 on the first day only


@pytest.fixture
def host(tour):
    return signed_in(make_caller("host", tour))


def _day(tour, index):
    return tour.start_date + datetime.timedelta(days=index)


def _desk(client, tour, **data):
    response = client.post(url("onsite", tour), data)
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
    zoneinfo.ZoneInfo(tour.timezone)

    def outside_at(hour):
        now = at(tour, hour)
        with mock.patch.object(timezone, "now", return_value=now):
            return onsite.outside_stated(volunteer, tour.start_date)

    assert outside_at(10) == ""
    assert outside_at(12) == onsite.HOURS_OUTSIDE

    # a point with check-ins stays and keeps its days
    page_url = url("onsite_points", tour)

    def post(**data):
        return host.post(page_url, data, follow=True).content.decode()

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
    page_url = url("person_delete", added)
    response = host.post(page_url, follow=True)
    assert "was checked in on site, so they cannot be deleted" in response.content.decode()
    assert Checkin.objects.filter(person=added).exists()


def test_vouchers_one_a_day_after_the_registration_desk_and_off_when_off(tour, volunteer, host):
    # check-in on, no registration point: no voucher
    """One shared world for several facets of one scenario; a world costs more than a check."""
    shown = host.get(url("people", tour), {"view": "onsite"})
    _desk(host, tour, action="voucher", person=volunteer.pk)
    assert not VoucherIssue.objects.filter(person=volunteer).exists()
    assert not shown.context["rows"][0].voucher_offered

    # check-in off: one voucher a day
    change(tour, checkin_enabled=False)
    shown = host.get(url("people", tour), {"view": "onsite"})
    assert shown.context["rows"][0].voucher_offered
    posted = {"action": "voucher", "person": volunteer.pk, "day": _day(tour, 0).isoformat()}
    _desk(host, tour, **posted)
    assert "already" in _desk(host, tour, **posted)
    _desk(host, tour, **{**posted, "day": _day(tour, 1).isoformat()})
    assert VoucherIssue.objects.filter(person=volunteer).count() == 2

    # check-in on: the voucher comes after the registration desk, of the picked day
    change(tour, checkin_enabled=True)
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
    shown = host.get(url("people", tour), {"view": "onsite", "day": picked})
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
    change(tour, vouchers_enabled=False, checkin_enabled=False)
    posted = {"person": volunteer.pk, "point": desk.pk}
    checkins = Checkin.objects.count()
    assert "Food vouchers are off" in _desk(host, tour, action="voucher", **posted)
    assert "Food vouchers are off" in _desk(host, tour, action="undo_voucher", **posted)
    assert "Pick a check-in point first" in _desk(host, tour, action="checkin", **posted)
    assert Checkin.objects.count() == checkins


def test_on_site_is_a_layout_of_everyone_and_the_filters_and_no_show_follow_the_day(
    tour, volunteer, host, django_assert_max_num_queries
):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    arrival = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    lunch = CheckinPoint.objects.create(tournament=tour, name="Lunch", daily=True)
    other = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    Checkin.objects.create(point=lunch, person=other, day=_day(tour, 0))

    opened = host.get(url("onsite", tour))
    assert opened.url == url("people", tour) + "?view=onsite"
    shown = host.get(url("people", tour), {"view": "onsite", "day": _day(tour, 0).isoformat()})
    assert shown.context["layout"] == "onsite"
    cells = {
        row.person.pk: [checkin is not None for _, checkin in row.cells]
        for row in shown.context["rows"]
    }
    assert cells == {volunteer.pk: [False, False], other.pk: [False, True]}
    [on_site] = [item for item in shown.context["nav_people"] if item["label"] == "On site"]
    assert on_site["active"] and on_site["url"].endswith("?view=onsite")
    picked = host.get(url("people", tour), {"view": "onsite", "person": str(other.pk)})
    assert [row.person for row in picked.context["rows"]] == [other]

    # not offered on a sports page
    sports = host.get(url("people", tour), {"view": "onsite", "sport": "soccer"})
    assert sports.context["layout"] == "table" and not sports.context["onsite_offered"]
    active = {item["label"]: item["active"] for item in sports.context["nav_people"]}
    assert active["Everyone"] and not active["On site"]

    # the filter links keep the picked day
    change(tour, vouchers_enabled=False)
    day = _day(tour, 1).isoformat()
    shown = host.get(url("people", tour), {"view": "onsite", "day": day, "show": "not_arrived"})
    assert [row.person for row in shown.context["rows"]] == [volunteer]
    assert f"day={day}" in shown.context["state"].clear_url
    [chip] = shown.context["chips"]
    assert f"day={day}" in chip["remove_url"]
    assert host.get(url("people", tour) + chip["remove_url"]).context["day_value"] == day

    # who never arrived is offered as no-show from the second day
    here = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    Checkin.objects.create(point=arrival, person=here, day=tour.start_date)
    fed = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    VoucherIssue.objects.create(person=fed, day=tour.start_date)  # collected a voucher: helped
    tz = zoneinfo.ZoneInfo(tour.timezone)

    def offered(day):
        now = datetime.datetime.combine(day, datetime.time(12), tzinfo=tz)
        rows = desk_rows(tour, [arrival], day, desk=arrival)
        with mock.patch.object(timezone, "now", return_value=now):
            return onsite.no_show_ids(tour, rows)

    assert offered(_day(tour, 0)) == set()
    with django_assert_max_num_queries(8):
        assert offered(_day(tour, 1)) == {volunteer.pk}
    assert Person.objects.filter(pk=volunteer.pk).exists()  # offered, never marked by itself


def test_dietary_requirements_for_the_caterer_organizers_and_the_volunteer(tour, volunteer, client):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    change(volunteer, dietary=["vegan"])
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
    assert volunteer.dietary == ["halal"]

    # enabling the questions does not clear answers on a page opened before
    change(volunteer, dietary=["vegan"], dietary_note="No nuts")
    change(tour, asks_dietary=False)
    page = opened_page(host, tour, volunteer, languages="German")
    change(tour, asks_dietary=True)
    assert host.post(person_url(tour, volunteer), page).status_code == 302
    volunteer.refresh_from_db()
    assert (volunteer.languages, volunteer.dietary, volunteer.dietary_note) == (
        "German",
        ["vegan"],
        "No nuts",
    )
    # Clearing every choice omits the multi-select, but the note is still submitted.
    assert post_person_page(host, tour, volunteer, dietary_note="").status_code == 302
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == ([], "")

    # an approved volunteer can clear their own answers; a section left out keeps them
    change(volunteer, dietary=["vegan"], dietary_note="No nuts")
    send = {"first_name": volunteer.first_name, "last_name": volunteer.last_name}
    record_application(tour, volunteer.user, details={"languages": "German"}, **send)
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == (["vegan"], "No nuts")  # section omitted
    record_application(tour, volunteer.user, details={"dietary": [], "dietary_note": ""}, **send)
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == ([], "")

    # the join form starts from an approved volunteer's answers
    applicant = make_applicant(
        tournament=tour, user=UserFactory(), status="approved", referee=False
    )
    change(applicant, dietary=["vegan"], dietary_note="no nuts")
    link = JoinLink.create_for(tour, label="Helpers")
    client.force_login(applicant.user)
    response = client.get(url("core:join_code", code=link.code))
    assert response.status_code == 200, response.get("Location")
    form = response.context["form"]
    assert (form.initial["dietary"], form.initial["dietary_note"]) == (["vegan"], "no nuts")
    change(applicant, dietary=[], dietary_note="")

    # the caterer gets counts and notes without names (accepted people only)
    approved = Person.objects.filter(tournament=tour, status=Person.Status.APPROVED).count()
    for name, diet, note in [("Ada", ["vegan"], ""), ("Bea", ["vegan", "halal"], "No nuts")]:
        PersonFactory(
            tournament=tour,
            first_name=name,
            status=Person.Status.APPROVED,
            dietary=diet,
            dietary_note=note,
        )
    PersonFactory(
        tournament=tour, first_name="Cy", status=Person.Status.APPLIED, dietary=["kosher"]
    )  # not accepted
    response = host.get(url("onsite_catering", tour))
    html = response.content.decode()
    assert response.context["counts"] == [("Vegan", 2), ("Halal", 1)]
    assert response.context["notes"] == ["No nuts"]
    assert (response.context["stated"], response.context["total"]) == (2, approved + 2)
    assert "Ada" not in html and "Bea" not in html and "Kosher" not in html


def test_the_sites_points_are_copied_once_and_a_copied_setup_has_nobody_checked_in(
    public_tournament,
):
    """One shared world for several facets of one scenario; a world costs more than a check."""
    host = signed_in(make_caller("host", public_tournament))
    shown = shown_rules(host.get(url("applications_settings", public_tournament)))
    host.post(url("applications_rules", public_tournament), {**shown, "checkin_enabled": "on"})
    names = list(public_tournament.checkin_points.values_list("name", flat=True))
    assert names == list(site_points().values_list("name", flat=True)) and names
    original = site_points().get(name=names[0])
    change(original, name="Gate")  # the copy keeps its own name
    assert copy_site_points(public_tournament) == 0
    assert public_tournament.checkin_points.filter(name=names[0], source__name="Gate").exists()

    # an older join form does not supply the new detail fields
    public_tournament.tshirts_enabled = True
    older = ApplicationForm(
        {**TICK, "first_name": "G", "last_name": "H"},
        tournament=public_tournament,
        join_link=JoinLink.create_for(public_tournament),
    )
    assert older.is_valid(), older.errors
    assert {"dietary", "dietary_note", "tshirt_size"}.isdisjoint(older.application()["details"])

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
