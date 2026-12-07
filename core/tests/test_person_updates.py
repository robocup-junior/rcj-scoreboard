"""The person's page as one form (``people/form.html``) and the updated fields of an application,
field by field (``core.people.updates``): the order of the cards, no duplicates, a row under each
updated field with the buttons its kind offers, what Keep and Put back do on Save, and the
"Updated" marker on Everyone and Volunteer applications."""

import datetime
import re
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core.calendar.hours import tournament_days
from core.people.models import Person, PersonAvailability
from core.people.updates import application_rows, keep_application, snapshot
from core.tests.factories import PersonFactory, UserFactory
from core.tests.person_page_helpers import person_page_data, person_url, post_person_page
from documents.models import ReviewOffer
from documents.tests.factories import DocumentFactory
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour(public_tournament):
    return public_tournament


def _window(person, hour=9, days=0, length=2):
    tour = person.tournament
    day = tournament_days(tour)[days]
    start = datetime.datetime.combine(
        day, datetime.time(hour), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )
    return PersonAvailability.objects.create(
        person=person, starts_at=start, ends_at=start + datetime.timedelta(hours=length)
    )


@pytest.fixture
def volunteer(tour):
    """An approved volunteer whose application a decider has seen (the copy is taken), with
    wishes, details, a day and a review number."""
    person = PersonFactory(
        tournament=tour,
        user=UserFactory(),
        status=Person.Status.APPROVED,
        league_type="rescue",
        gender="female",
        age=30,
        tshirt_size="m",
        languages="English",
        application_note="First note",
        applied_at=timezone.now(),
        decided_at=timezone.now(),
        preferred_roles=[{"role_name": "Rescue: Judge", "league": None, "rank": 1}],
    )
    person.email = person.user.email
    person.save(update_fields=["email"])
    _window(person)
    keep_application(person)
    return person


def _change(person, **fields):
    for name, value in fields.items():
        setattr(person, name, value)
    person.wishes_changed_at = timezone.now()
    person.save()


def _keys(person):
    return {row.key: row for row in application_rows(person)}


# -- which fields get a row, and which buttons ------------------------------------------------


def test_every_saved_kind_gets_a_row_with_keep_and_put_back(tour, volunteer):
    from core.tests.factories import LeagueFactory

    document = DocumentFactory(league=LeagueFactory(tournament=tour), requirement="off")
    _window(volunteer, days=1)
    ReviewOffer.objects.create(person=volunteer, document=document, count=2)
    _change(
        volunteer,
        gender="male",
        age=31,
        tshirt_size="l",
        languages="English, German",
        application_note="Second note",
        preferred_roles=[
            {"role_name": "Rescue: Judge", "league": None, "rank": 1},
            {"role_name": "Soccer: Referee", "league": None, "rank": 2},
        ],
    )

    rows = _keys(volunteer)

    day = tournament_days(tour)[1].isoformat()
    assert set(rows) == {
        "wishes",
        "detail:gender",
        "detail:age",
        "detail:tshirt_size",
        "detail:languages",
        "detail:application_note",
        f"day:{day}",
        "offers",
    }
    assert all(row.kind == "saved" and row.actions == ("keep", "back") for row in rows.values())
    assert (
        rows["detail:languages"].was == "English"
        and rows["detail:languages"].now == "English, German"
    )
    assert (
        rows[f"day:{day}"].was == "not available" and rows[f"day:{day}"].now == "09:00\u201311:00"
    )


def test_a_field_changed_back_to_the_copy_has_no_row(volunteer):
    _change(volunteer, age=31)
    assert "detail:age" in _keys(volunteer)
    _change(volunteer, age=30)
    assert _keys(volunteer) == {}


def test_a_person_without_a_copy_or_not_approved_has_no_rows(volunteer):
    _change(volunteer, age=99)
    assert _keys(volunteer)
    volunteer.status = Person.Status.APPLIED
    volunteer.save(update_fields=["status"])
    assert application_rows(volunteer) == []  # an applicant has nothing to compare with
    volunteer.status = Person.Status.APPROVED
    volunteer.application_decided = {}
    volunteer.save(update_fields=["status", "application_decided"])
    assert application_rows(volunteer) == []


def test_the_first_change_of_someone_approved_without_a_decision_takes_the_copy(tour):
    from core.people.applications import record_application

    person = PersonFactory(tournament=tour, user=UserFactory(), status="approved", age=20)
    assert person.application_decided == {}
    record_application(
        tour,
        person.user,
        first_name=person.first_name,
        last_name=person.last_name,
        details={"age": 21},
    )
    person.refresh_from_db()
    assert person.application_decided["details"]["age"] == 20  # what a decider would have seen
    assert _keys(person)["detail:age"].was == "20"


# -- what Save does with the choices ------------------------------------------------------------


def test_keep_settles_a_row_and_the_mark_clears_when_none_is_left(host_client, tour, volunteer):
    _change(volunteer, age=31, languages="English, German")

    post_person_page(host_client, tour, volunteer, **{"settle__detail:age": "keep"})
    volunteer.refresh_from_db()
    assert set(_keys(volunteer)) == {"detail:languages"}
    assert volunteer.wishes_changed_at is not None  # a row is left: still updated

    post_person_page(host_client, tour, volunteer, **{"settle__detail:languages": "keep"})
    volunteer.refresh_from_db()
    assert _keys(volunteer) == {}
    assert volunteer.wishes_changed_at is None and volunteer.decided_by is not None


def test_a_save_without_settling_leaves_the_rows_and_the_mark(host_client, tour, volunteer):
    _change(volunteer, age=31)
    post_person_page(host_client, tour, volunteer)
    volunteer.refresh_from_db()
    assert set(_keys(volunteer)) == {"detail:age"}
    assert volunteer.wishes_changed_at is not None


def test_put_back_restores_the_old_value(host_client, tour, volunteer):
    from core.tests.factories import LeagueFactory

    document = DocumentFactory(league=LeagueFactory(tournament=tour), requirement="off")
    ReviewOffer.objects.create(person=volunteer, document=document, count=1)
    keep_application(volunteer)
    ReviewOffer.objects.filter(person=volunteer).update(count=5)
    _change(
        volunteer,
        age=31,
        application_note="Second note",
        preferred_roles=[{"role_name": "Soccer: Referee", "league": None, "rank": 1}],
    )
    choices = {f"settle__{key}": "back" for key in _keys(volunteer)}

    response = post_person_page(host_client, tour, volunteer, **choices)

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.age == 30
    assert volunteer.application_note == "First note"
    assert volunteer.preferred_roles == [{"role_name": "Rescue: Judge", "league": None, "rank": 1}]
    assert ReviewOffer.objects.get(person=volunteer).count == 1
    assert _keys(volunteer) == {} and volunteer.wishes_changed_at is None


def test_a_day_put_back_is_the_posted_pick(host_client, tour, volunteer):
    """The page fills the day's controls from the old pick; the post carries them."""
    day = tournament_days(tour)[1].isoformat()
    _window(volunteer, days=1, hour=8, length=3)
    _change(volunteer)
    assert f"day:{day}" in _keys(volunteer)
    data = person_page_data(volunteer)
    data["available_days"] = [tournament_days(tour)[0].isoformat()]  # the day is unticked again
    data[f"settle__day:{day}"] = "back"
    data["confirm_availability"] = "on"

    response = host_client.post(person_url(tour, volunteer), data)

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert not volunteer.availability.filter(starts_at__date=tournament_days(tour)[1]).exists()
    assert _keys(volunteer) == {}


# -- the page -------------------------------------------------------------------------------------


def test_the_page_is_one_form_in_the_proposed_order_without_duplicates(client_for, tour):
    referee = RefereeFactory(
        tournament=tour,
        person__first_name="Rosa",
        person__last_name="Ref",
        person__user=UserFactory(),
    )
    referee.person.email = referee.person.user.email
    referee.person.save(update_fields=["email"])
    html = client_for("host").get(person_url(tour, referee.person)).content.decode()

    titles = re.findall(r'<div class="panel-title" id="([a-z-]+)-title">', html)
    assert titles == ["roles", "availability", "referee", "about", "notes", "account"]
    assert html.count('method="post" id="person-form"') == 1
    header = html.index("person-header")
    assert header < html.index('id="roles-title"')
    assert html.index('id="account-title"') < html.index("Delete referee record")
    # The one place for each thing.
    assert "Add conflicts" not in html and "Referee experience:" not in html
    assert html.count('id="referee-conflicts-title"') == 1
    assert "---------" not in html
    assert ">Not given<" in html
    assert 'name="settle__' not in html  # no row, no hidden choice
    assert "Edit person" not in html and "Rosa Ref" in html


def test_the_header_says_who_decided_and_when_and_counts_the_updates(client_for, tour, volunteer):
    _change(volunteer, age=31, languages="English, German")
    html = client_for("host").get(person_url(tour, volunteer)).content.decode()
    assert "Approved" in html and "Updated their application" in html
    assert "2 fields below show what changed" in html and "Go to the first" in html
    assert re.search(r'<span class="pill warn">Updated</span>', html)
    assert html.count("data-field-update") == 2
    for choice in ("Keep", "Put back"):
        assert f">{choice}</button>" in html
    assert 'was <span class="diff-old">30</span>' in html


def test_an_applicant_page_says_they_are_waiting(client_for, tour):
    applicant = PersonFactory(
        tournament=tour, status="applied", league_type="rescue", applied_at=timezone.now()
    )
    html = client_for("host").get(person_url(tour, applicant)).content.decode()
    assert "Waiting for approval" in html and "Volunteer applications" in html


def test_the_roles_card_lists_their_wishes_with_the_new_one_marked(client_for, tour, volunteer):
    _change(
        volunteer,
        preferred_roles=[
            {"role_name": "Rescue: Judge", "league": None, "rank": 1},
            {"role_name": "Soccer: Referee", "league": None, "rank": 2},
        ],
    )
    page = client_for("host").get(person_url(tour, volunteer))
    wishes = page.context["wishes"]
    assert [(w["role_name"], w["new"]) for w in wishes] == [
        ("Rescue: Judge", False),
        ("Soccer: Referee", True),
    ]
    assert "Their wishes" in page.content.decode()


def test_a_committee_sees_the_rows_of_the_application_but_not_the_organizer_notes(
    client_for, tour, volunteer
):
    _change(volunteer, age=31)
    page = client_for("rescue.committee").get(person_url(tour, volunteer))
    html = page.content.decode()
    assert page.status_code == 200 and "data-field-update" in html
    assert 'id="notes-title"' in html and "Organizer notes" not in html


# -- the markers ------------------------------------------------------------------------------------


def test_everyone_marks_an_updated_person_inside_the_name_link(client_for, tour, volunteer):
    other = PersonFactory(
        tournament=tour, status="approved", league_type="rescue", last_name="Quiet"
    )
    _change(volunteer, age=31)
    html = (
        client_for("host")
        .get(reverse("tournament:people", kwargs={"slug": tour.slug}))
        .content.decode()
    )
    link = re.search(
        rf'<a href="[^"]*/people/{volunteer.pk}/edit/[^"]*#updates">(.*?)</a>', html, re.S
    )
    assert link and 'class="pill warn" aria-hidden="true">Updated' in link.group(1)
    assert "updated their application since the last decision" in link.group(1)
    quiet = re.search(rf'<a href="[^"]*/people/{other.pk}/edit/[^"]*">(.*?)</a>', html, re.S)
    assert quiet and "Updated" not in quiet.group(1)


def test_everyone_marks_a_referee_whose_answers_have_an_open_row_for_those_who_read_them(
    client_for, tour
):
    from core.tests.factories import LeagueFactory

    league = LeagueFactory(tournament=tour, league_type="soccer")
    RefereeFactory(
        tournament=tour,
        person__status="approved",
        person__league_type="soccer",
        person__referee_answers={"can": [league.pk], "want": [], "organizations": ["Robo Club"]},
        person__referee_answers_decided={"can": [league.pk]},
    )
    url = reverse("tournament:people", kwargs={"slug": tour.slug})
    assert "Updated</span>" in client_for("host").get(url).content.decode()
    assert "Updated</span>" in client_for("soccer.committee").get(url).content.decode()


def test_volunteer_applications_link_the_name_sort_updated_first_and_count_them(
    client_for, tour, volunteer
):
    quiet = PersonFactory(
        tournament=tour,
        status="approved",
        league_type="rescue",
        last_name="Quiet",
        applied_at=timezone.now() - datetime.timedelta(days=3),
    )
    _change(volunteer, age=31)
    page = client_for("host").get(
        reverse("tournament:applications_approved", kwargs={"slug": tour.slug})
    )
    html = page.content.decode()

    assert page.context["people"][0].pk == volunteer.pk
    assert "(1 updated)" in html
    assert re.search(rf'<a href="[^"]*/people/{volunteer.pk}/edit/[^"]*#updates">', html)
    assert quiet.pk in [p.pk for p in page.context["people"]]
    assert "applications-update-card" not in html and "Updated in their application" not in html
    assert f'id="person-{volunteer.pk}"' in html


def test_an_application_row_keeps_the_full_answers_only_for_someone_without_a_record(
    client_for, tour
):
    from core.tests.factories import LeagueFactory

    league = LeagueFactory(tournament=tour, league_type="soccer")
    answers = {"can": [league.pk], "want": [], "organizations": ["Robo Club"]}
    waiting = PersonFactory(
        tournament=tour,
        status="applied",
        applied_at=timezone.now(),
        referee_answers=answers,
        preferred_roles=[{"role_name": "Referee", "league": None, "rank": 1}],
    )
    referee = RefereeFactory(
        tournament=tour,
        person__status="approved",
        person__applied_at=timezone.now(),
        person__referee_answers=answers,
        person__referee_answers_decided=answers,
    )
    approved = client_for("host").get(
        reverse("tournament:applications_approved", kwargs={"slug": tour.slug})
    )
    [row] = [p for p in approved.context["people"] if p.pk == referee.person_id]
    assert row.referee_card == []
    pending = client_for("host").get(reverse("tournament:applications", kwargs={"slug": tour.slug}))
    [row] = [p for p in pending.context["people"] if p.pk == waiting.pk]
    assert dict(row.referee_card)["Organizations"] == "Robo Club"


def test_snapshot_is_json_safe_and_compares_equal(volunteer):
    import json

    assert (
        json.loads(json.dumps(snapshot(volunteer)))
        == snapshot(volunteer)
        == volunteer.application_decided
    )
