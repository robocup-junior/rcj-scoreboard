"""On site (Shape 6, ``core.people.onsite``): check-in at a point once or each day, a warning
outside the stated times, one food voucher a day once checked in at the registration desk, the
desk as Everyone's On site layout, "Did not show up" offered from the second day,
the caterer's counts without names, dietary requirements for organizers only, and the default
check-in points a tournament copies."""

import datetime
import zoneinfo

import pytest
from django.db import connection
from django.urls import reverse

from core.forms.join import VolunteerForm as JoinForm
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


def _everyone(tour):
    return reverse("tournament:people", kwargs={"slug": tour.slug})


def _desk(client, tour, **data):
    url = reverse("tournament:onsite", kwargs={"slug": tour.slug})
    response = client.post(url, data)
    return " ".join(str(m) for m in response.wsgi_request._messages)


def test_a_point_checks_in_once_and_a_daily_point_once_each_day(tour, volunteer):
    arrival = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    daily = CheckinPoint.objects.create(tournament=tour, name="Each day", daily=True)

    check_in(arrival, volunteer, _day(tour, 0), None)
    with pytest.raises(OnsiteRefused, match="already"):
        check_in(arrival, volunteer, _day(tour, 1), None)
    for index in (0, 1):
        check_in(daily, volunteer, _day(tour, index), None)
    with pytest.raises(OnsiteRefused, match="already"):
        check_in(daily, volunteer, _day(tour, 1), None)

    assert arrival.checkins.count() == 1 and daily.checkins.count() == 2


def test_a_check_in_outside_the_stated_days_is_kept_with_a_warning(tour, volunteer, host):
    point = CheckinPoint.objects.create(tournament=tour, name="Each day", daily=True)
    posted = {"action": "checkin", "person": volunteer.pk, "point": point.pk}

    assert DAY_NOT_STATED not in _desk(host, tour, **posted, day=_day(tour, 0).isoformat())
    assert DAY_NOT_STATED in _desk(host, tour, **posted, day=_day(tour, 1).isoformat())
    assert {c.day for c in Checkin.objects.filter(person=volunteer)} == {
        _day(tour, 0),
        _day(tour, 1),
    }


def test_check_in_without_a_registration_point_blocks_vouchers(tour, volunteer, host):
    shown = host.get(_everyone(tour), {"view": "onsite"})
    _desk(host, tour, action="voucher", person=volunteer.pk)
    assert not VoucherIssue.objects.filter(person=volunteer).exists()
    assert not shown.context["rows"][0].voucher_offered


def test_vouchers_only_allows_one_voucher_per_day(tour, volunteer, host):
    tour.checkin_enabled = False
    tour.save(update_fields=["checkin_enabled"])
    shown = host.get(_everyone(tour), {"view": "onsite"})
    assert shown.context["rows"][0].voucher_offered
    posted = {"action": "voucher", "person": volunteer.pk, "day": _day(tour, 0).isoformat()}
    _desk(host, tour, **posted)
    assert "already" in _desk(host, tour, **posted)
    _desk(host, tour, **{**posted, "day": _day(tour, 1).isoformat()})
    assert VoucherIssue.objects.filter(person=volunteer).count() == 2


def test_at_a_point_with_its_own_day_the_voucher_is_of_the_picked_day(tour, volunteer, host):
    desk = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    training = CheckinPoint.objects.create(tournament=tour, name="Training", day=_day(tour, 0))
    picked = _day(tour, 1).isoformat()

    shown = host.get(_everyone(tour), {"view": "onsite", "day": picked})
    assert shown.context["day_value"] == picked  # the voucher buttons post the picked day
    assert shown.context["points"] == [desk]  # training checks in on its own day only
    _desk(host, tour, action="checkin", person=volunteer.pk, point=desk.pk, day=picked)
    _desk(host, tour, action="voucher", person=volunteer.pk, day=picked)
    _desk(host, tour, action="checkin", person=volunteer.pk, point=training.pk, day=picked)

    assert VoucherIssue.objects.get(person=volunteer).day == _day(tour, 1)
    assert Checkin.objects.get(point=training).day == _day(tour, 0)  # the point's own day


def test_the_voucher_comes_after_the_registration_desk(tour, volunteer, host):
    desk = CheckinPoint.objects.create(tournament=tour, name="Arrival", daily=True)
    lunch = CheckinPoint.objects.create(tournament=tour, name="Lunch", daily=True)
    day = _day(tour, 0).isoformat()

    _desk(host, tour, action="checkin", person=volunteer.pk, point=lunch.pk, day=day)
    assert "not checked in at Arrival" in _desk(
        host, tour, action="voucher", person=volunteer.pk, day=day
    )
    assert not VoucherIssue.objects.exists()
    _desk(host, tour, action="checkin", person=volunteer.pk, point=desk.pk, day=day)
    [row] = desk_rows(tour, [desk, lunch], _day(tour, 0), desk=desk)
    [tomorrow] = desk_rows(tour, [desk], _day(tour, 1), desk=desk)
    assert row.voucher_offered and not tomorrow.voucher_offered
    _desk(host, tour, action="voucher", person=volunteer.pk, day=day)
    assert VoucherIssue.objects.get(person=volunteer).day == _day(tour, 0)


def test_on_site_is_a_layout_of_everyone_with_a_column_per_point(tour, volunteer, host):
    CheckinPoint.objects.create(tournament=tour, name="Arrival")
    lunch = CheckinPoint.objects.create(tournament=tour, name="Lunch", daily=True)
    other = make_volunteer(tour)
    Checkin.objects.create(point=lunch, person=other, day=_day(tour, 0))

    opened = host.get(reverse("tournament:onsite", kwargs={"slug": tour.slug}))
    assert opened.url == _everyone(tour) + "?view=onsite"
    shown = host.get(_everyone(tour), {"view": "onsite", "day": _day(tour, 0).isoformat()})
    assert shown.context["layout"] == "onsite"
    cells = {
        row.person.pk: [checkin is not None for _, checkin in row.cells]
        for row in shown.context["rows"]
    }
    assert cells == {volunteer.pk: [False, False], other.pk: [False, True]}
    [on_site] = [item for item in shown.context["nav_people"] if item["label"] == "On site"]
    assert on_site["active"] and on_site["url"].endswith("?view=onsite")

    picked = host.get(_everyone(tour), {"view": "onsite", "person": str(other.pk)})
    assert [row.person for row in picked.context["rows"]] == [other]


def test_on_site_is_not_offered_on_a_sports_page(tour, host):
    shown = host.get(_everyone(tour), {"view": "onsite", "sport": "soccer"})

    assert shown.context["layout"] == "table" and not shown.context["onsite_offered"]
    active = {item["label"]: item["active"] for item in shown.context["nav_people"]}
    assert active["Everyone"] and not active["On site"]


def test_a_point_with_check_ins_stays_and_keeps_its_days(tour, volunteer, host):
    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    Checkin.objects.create(point=point, person=volunteer, day=tour.start_date)
    url = reverse("tournament:onsite_points", kwargs={"slug": tour.slug})

    def post(**data):
        return host.post(url, data, follow=True).content.decode()

    assert "has 1 check-in, so it stays" in post(action="delete", point=point.pk)
    prefix = f"p{point.pk}"
    moved = post(
        action="save", point=point.pk, **{f"{prefix}-name": "Arrival", f"{prefix}-daily": "on"}
    )
    assert "keeps its days" in moved
    assert "Saved the point Gate" in post(
        action="save", point=point.pk, **{f"{prefix}-name": "Gate"}
    )
    point.refresh_from_db()
    assert (point.name, point.daily) == ("Gate", False)


def test_the_desk_refuses_vouchers_while_off_and_points_while_check_in_is_off(
    tour, volunteer, host
):
    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    posted = {"person": volunteer.pk, "point": point.pk}
    tour.vouchers_enabled = tour.checkin_enabled = False
    tour.save()

    assert "Food vouchers are off" in _desk(host, tour, action="voucher", **posted)
    assert "Food vouchers are off" in _desk(host, tour, action="undo_voucher", **posted)
    assert "Pick a check-in point first" in _desk(host, tour, action="checkin", **posted)
    assert not Checkin.objects.exists()


def test_a_day_without_points_lists_volunteers_and_filter_links_keep_the_day(tour, volunteer, host):
    tour.vouchers_enabled = False
    tour.save()
    CheckinPoint.objects.create(tournament=tour, name="Training", day=_day(tour, 0))
    day = _day(tour, 1).isoformat()

    shown = host.get(_everyone(tour), {"view": "onsite", "day": day, "show": "not_arrived"})
    assert [row.person for row in shown.context["rows"]] == [volunteer]
    assert f"day={day}" in shown.context["state"].clear_url
    [chip] = shown.context["chips"]
    assert f"day={day}" in chip["remove_url"]
    assert host.get(_everyone(tour) + chip["remove_url"]).context["day_value"] == day


def test_who_never_arrived_is_offered_as_no_show_from_the_second_day(
    tour, volunteer, django_assert_max_num_queries
):
    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    here = make_volunteer(tour)
    Checkin.objects.create(point=point, person=here, day=tour.start_date)
    fed = make_volunteer(tour)  # never checked in, but collected a voucher: they helped
    VoucherIssue.objects.create(person=fed, day=tour.start_date)
    tz = zoneinfo.ZoneInfo(tour.timezone)

    def offered(day):
        now = datetime.datetime.combine(day, datetime.time(12), tzinfo=tz)
        rows = desk_rows(tour, [point], day, desk=point)
        return onsite.no_show_ids(tour, rows, now)

    assert offered(_day(tour, 0)) == set()
    with django_assert_max_num_queries(7):
        assert offered(_day(tour, 1)) == {volunteer.pk}
    assert Person.objects.filter(pk=volunteer.pk).exists()  # offered, never marked by itself


def test_people_delete_refuses_someone_checked_in(tour, host):
    added = PersonFactory(tournament=tour, status=Person.Status.APPROVED, applied_at=None)
    point = CheckinPoint.objects.create(tournament=tour, name="Arrival")
    Checkin.objects.create(point=point, person=added, day=tour.start_date)
    url = reverse("tournament:person_delete", kwargs={"slug": tour.slug, "pk": added.pk})

    response = host.post(url, follow=True)

    assert "was checked in on site, so they cannot be deleted" in response.content.decode()
    assert Checkin.objects.filter(person=added).exists()


def test_an_older_join_form_does_not_supply_new_detail_fields(tour):
    tour.tshirts_enabled = True
    form = JoinForm(
        {**TICK, "first_name": "G", "last_name": "H"},
        tournament=tour,
        join_link=JoinLink.create_for(tour),
    )
    assert form.is_valid(), form.errors
    assert {"dietary", "dietary_note", "tshirt_size"}.isdisjoint(form.details())


def test_a_check_in_outside_the_stated_hours_is_warned_about(tour, volunteer):
    tz = zoneinfo.ZoneInfo(tour.timezone)

    def at(hour):
        return datetime.datetime.combine(tour.start_date, datetime.time(hour), tzinfo=tz)

    assert onsite.outside_stated(volunteer, tour.start_date, at(10)) == ""
    assert onsite.outside_stated(volunteer, tour.start_date, at(12)) == onsite.HOURS_OUTSIDE


def test_a_default_another_request_added_meanwhile_is_skipped(monkeypatch):
    CheckinPoint.objects.create(name="Arrival")  # added after this request read the list
    monkeypatch.setattr(onsite, "site_points", CheckinPoint.objects.none)

    assert load_bundled() == 2
    assert sorted(CheckinPoint.objects.values_list("name", flat=True)) == [
        "Arrival",
        "Each day",
        "Referee training",
    ]


def test_the_caterer_gets_counts_and_notes_without_names(tour, host):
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

    url = reverse("tournament:onsite_catering", kwargs={"slug": tour.slug})
    response = host.get(url)
    html = response.content.decode()

    assert response.context["counts"] == [("Vegan", 2), ("Halal", 1)]
    assert response.context["notes"] == ["No nuts"]
    assert (response.context["stated"], response.context["total"]) == (2, 2)
    assert "Ada" not in html and "Bea" not in html and "Kosher" not in html


def test_only_who_manages_all_volunteers_sees_and_changes_dietary_requirements(tour, volunteer):
    volunteer.dietary = ["vegan"]
    volunteer.save(update_fields=["dietary"])
    committee = signed_in(make_caller("rescue.committee", tour))
    host = signed_in(make_caller("host", tour))

    assert 'name="dietary"' not in committee.get(person_url(tour, volunteer)).content.decode()
    post_person_page(committee, tour, volunteer, dietary=["halal"])
    volunteer.refresh_from_db()
    assert volunteer.dietary == ["vegan"]

    assert 'name="dietary"' in host.get(person_url(tour, volunteer)).content.decode()
    post_person_page(host, tour, volunteer, dietary=["halal"])
    volunteer.refresh_from_db()
    assert volunteer.dietary == ["halal"]


def test_enabling_dietary_questions_does_not_clear_answers_on_an_open_page(tour, volunteer):
    host = signed_in(make_caller("host", tour))
    volunteer.dietary, volunteer.dietary_note = ["vegan"], "No nuts"
    volunteer.save(update_fields=["dietary", "dietary_note"])
    tour.asks_dietary = False
    tour.save(update_fields=["asks_dietary"])
    page = opened_page(host, tour, volunteer, languages="German")
    tour.asks_dietary = True
    tour.save(update_fields=["asks_dietary"])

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


def test_an_approved_volunteer_can_clear_their_own_dietary_answers(tour, volunteer):
    volunteer.dietary, volunteer.dietary_note = ["vegan"], "No nuts"
    volunteer.save(update_fields=["dietary", "dietary_note"])
    send = {"first_name": volunteer.first_name, "last_name": volunteer.last_name}

    record_application(tour, volunteer.user, details={"languages": "German"}, **send)
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == (["vegan"], "No nuts")  # section omitted

    record_application(tour, volunteer.user, details={"dietary": [], "dietary_note": ""}, **send)
    volunteer.refresh_from_db()
    assert (volunteer.dietary, volunteer.dietary_note) == ([], "")


def test_turning_check_in_on_copies_the_sites_points_once(public_tournament):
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


def test_the_copied_setup_has_the_points_but_nobody_checked_in(tour, volunteer):
    point = CheckinPoint.objects.create(tournament=tour, name="Training", day=_day(tour, 2))
    Checkin.objects.create(point=point, person=volunteer, day=point.day)
    target = TournamentFactory(slug="next", start_date=tour.start_date, end_date=tour.start_date)

    copy_setup(tour, target)

    [copied] = target.checkin_points.all()
    assert (copied.name, copied.day) == ("Training", None)  # its day is not in the target
    assert not copied.checkins.exists()


def test_the_join_form_starts_from_an_approved_volunteers_dietary_answers(client, tour):
    volunteer = make_applicant(
        tournament=tour, user=UserFactory(), status="approved", referee=False
    )
    volunteer.dietary, volunteer.dietary_note = ["vegan"], "no nuts"
    volunteer.save()
    link = JoinLink.create_for(tour, label="Helpers")
    client.force_login(volunteer.user)
    response = client.get(reverse("core:join_code", args=[link.code]))
    assert response.status_code == 200, response.get("Location")
    form = response.context["form"]
    assert (form.initial["dietary"], form.initial["dietary_note"]) == (["vegan"], "no nuts")


def test_the_database_deletes_on_site_rows_with_the_person_for_the_previous_release(
    tour,
):
    volunteer = PersonFactory(tournament=tour)
    point = CheckinPoint.objects.create(tournament=tour, name="Gate")
    Checkin.objects.create(point=point, person=volunteer, day=tour.start_date)
    VoucherIssue.objects.create(person=volunteer, day=tour.start_date)
    with connection.cursor() as cursor:  # no Django collector, as the previous release deletes
        cursor.execute("DELETE FROM core_person WHERE id = %s", [volunteer.pk])
    assert not Checkin.objects.exists()
    assert not VoucherIssue.objects.exists()
