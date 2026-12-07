"""The person's page as one form (``people/form.html``) and what an application updates
(``core.people.updates``).

A volunteer's personal details and days are saved at once and wait for nobody. Three things wait
for a reader and mark the person "Updated": new wishes (cleared by saving the person's page), a
changed note (cleared by Mark as read) and the referee's answers (rows with Use this / Keep
current, advanced by an organizer's or the Soccer committee's save)."""

import datetime
import re
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core.calendar.hours import tournament_days
from core.people.applications import record_application, wishes_changed
from core.people.models import Person, PersonAvailability
from core.people.service import assign_role, referee_role
from core.people.updates import application_rows, keep_application, note_unread, snapshot
from core.tests.factories import LeagueFactory, PersonFactory, UserFactory
from core.tests.person_page_helpers import person_page_data, person_url, post_person_page
from documents.models import ReviewOffer
from documents.tests.factories import DocumentFactory
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    StageFactory,
)
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

RESCUE_JUDGE = {"role_name": "Rescue: Judge", "league": None, "rank": 1}
REFEREE = {"role_name": "Soccer: Referee", "league": None, "rank": 2}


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
    """An approved volunteer whose application a decider has seen (the copy is taken)."""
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
        preferred_roles=[RESCUE_JUDGE],
    )
    person.email = person.user.email
    person.save(update_fields=["email"])
    _window(person)
    keep_application(person)
    return person


def _apply(person, **kwargs):
    """The application sent again, as the volunteer page does (``record_application``)."""
    kwargs.setdefault("wishes", ())
    return record_application(
        person.tournament,
        person.user,
        first_name=person.first_name,
        last_name=person.last_name,
        **kwargs,
    )


def _change(person, **fields):
    for name, value in fields.items():
        setattr(person, name, value)
    person.save()


def _page(client_for, tour, person, who="host"):
    return client_for(who).get(person_url(tour, person))


# -- personal details and days are saved at once -------------------------------------------------


def test_personal_details_days_and_review_numbers_are_saved_with_no_marker(tour, volunteer):
    document = DocumentFactory(league=LeagueFactory(tournament=tour), requirement="off")
    day = tournament_days(tour)[1]

    person = _apply(
        volunteer,
        details={"gender": "male", "age": 31, "tshirt_size": "l", "languages": "English, German"},
        review_counts={document: 2},
        availability={day: None},
    )

    person.refresh_from_db()
    assert (person.gender, person.age, person.tshirt_size) == ("male", 31, "l")
    assert person.languages == "English, German"
    assert ReviewOffer.objects.get(person=person).count == 2
    assert person.availability.filter(starts_at__date=day).exists()
    assert person.wishes_changed_at is None
    assert not note_unread(person) and application_rows(person) == []


def test_new_wishes_mark_the_person_and_each_new_wish_is_marked_in_the_list(
    client_for, tour, volunteer
):
    person = _apply(volunteer, wishes=[])
    assert person.wishes_changed_at is None  # nothing new
    volunteer.preferred_roles = [RESCUE_JUDGE, {"role_name": "Referee", "league": None, "rank": 2}]
    volunteer.wishes_changed_at = timezone.now()
    volunteer.save()

    [row] = application_rows(volunteer)
    assert row.key == "wishes" and row.buttons == []
    page = _page(client_for, tour, volunteer)
    html = page.content.decode()
    assert page.context["updated"] and page.context["update_count"] == 1
    # One way to show it: a pill on the new wish (with the role's own name) and one line to apply.
    assert re.search(r"Soccer: Referee <span class=\"pill warn\">New", html)
    assert html.count(">New<") == 1
    assert "To give a role, tick it in Assigned roles and save." in html
    assert "data-field-update" not in html and "diff-old" not in html


def test_saving_the_page_clears_the_wishes_part_and_takes_the_copy(host_client, tour, volunteer):
    _change(volunteer, preferred_roles=[RESCUE_JUDGE, REFEREE], wishes_changed_at=timezone.now())

    response = post_person_page(host_client, tour, volunteer)

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert volunteer.wishes_changed_at is None and volunteer.decided_by is not None
    assert volunteer.application_decided["wishes"] == [RESCUE_JUDGE, REFEREE]
    assert application_rows(volunteer) == [] and not wishes_changed(volunteer)


def test_a_person_without_a_copy_gets_one_on_their_first_change_and_on_save(
    host_client, tour, volunteer
):
    Person.objects.filter(pk=volunteer.pk).update(application_decided={})
    volunteer.refresh_from_db()
    assert application_rows(volunteer) == [] and not note_unread(volunteer)

    person = _apply(volunteer, details={"application_note": "Second note"})
    assert person.application_decided == {"wishes": [RESCUE_JUDGE], "note": "First note"}
    assert note_unread(person)

    Person.objects.filter(pk=volunteer.pk).update(application_decided={})
    post_person_page(host_client, tour, volunteer)
    volunteer.refresh_from_db()
    assert volunteer.application_decided["note"] == "Second note"


def test_the_copy_holds_the_wishes_and_the_note_only(volunteer):
    import json

    assert set(volunteer.application_decided) == {"wishes", "note"}
    assert json.loads(json.dumps(snapshot(volunteer))) == snapshot(volunteer)


# -- the volunteer's note --------------------------------------------------------------------------


def test_a_changed_note_marks_the_person_and_mark_as_read_clears_only_that(
    client_for, host_client, tour, volunteer
):
    _change(volunteer, preferred_roles=[RESCUE_JUDGE, REFEREE], wishes_changed_at=timezone.now())
    _apply(volunteer, details={"application_note": "Second note"})
    html = _page(client_for, tour, volunteer).content.decode()
    assert re.search(r'id="note-title">Note from the volunteer', html)
    assert "Second note" in html and ">Mark as read</button>" in html
    assert 'form="note-read-form"' in html

    response = host_client.post(person_url(tour, volunteer), {"mark_note_read": "1"})

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert not note_unread(volunteer)
    assert volunteer.application_decided["note"] == "Second note"
    assert volunteer.wishes_changed_at is not None  # the wishes part stays
    assert volunteer.first_name == volunteer.first_name and volunteer.age == 30
    html = _page(client_for, tour, volunteer).content.decode()
    assert "Mark as read" not in html and 'class="pill warn">Updated' in html


def test_saving_the_page_does_not_mark_the_note_as_read(host_client, tour, volunteer):
    _apply(volunteer, details={"application_note": "Second note"})
    post_person_page(host_client, tour, volunteer)
    volunteer.refresh_from_db()
    assert note_unread(volunteer)


def test_marking_the_note_read_needs_no_valid_form_and_changes_nothing_else(
    host_client, tour, volunteer
):
    _apply(volunteer, details={"application_note": "Second note"})
    before = Person.objects.values().get(pk=volunteer.pk)

    host_client.post(person_url(tour, volunteer), {"mark_note_read": "1", "first_name": ""})

    after = Person.objects.values().get(pk=volunteer.pk)
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {"application_decided"}


@pytest.mark.parametrize("who", ["host", "rescue.committee"])
def test_a_reader_in_scope_sees_the_note_and_marks_it_read(client_for, tour, volunteer, who):
    _apply(volunteer, details={"application_note": "Second note"})
    page = _page(client_for, tour, volunteer, who)
    assert page.status_code == 200 and "Second note" in page.content.decode()
    assert "Mark as read" in page.content.decode()

    response = client_for(who).post(person_url(tour, volunteer), {"mark_note_read": "1"})

    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert not note_unread(volunteer)


def test_nobody_out_of_scope_marks_a_note_read(client_for, tour, volunteer):
    _apply(volunteer, details={"application_note": "Second note"})
    for who in ("soccer.committee", "referee"):
        response = client_for(who).post(person_url(tour, volunteer), {"mark_note_read": "1"})
        assert response.status_code == 403, who
    volunteer.refresh_from_db()
    assert note_unread(volunteer)


# -- the page ---------------------------------------------------------------------------------------


def test_the_page_is_one_form_in_order_with_its_buttons_at_the_end(client_for, tour):
    referee = RefereeFactory(
        tournament=tour,
        person__first_name="Rosa",
        person__last_name="Ref",
        person__user=UserFactory(),
        person__application_note="Hello",
    )
    referee.person.email = referee.person.user.email
    referee.person.save(update_fields=["email"])
    html = client_for("host").get(person_url(tour, referee.person)).content.decode()

    titles = re.findall(r'<div class="panel-title" id="([a-z-]+)-title">', html)
    assert titles == ["roles", "availability", "referee", "about", "note", "notes", "account"]
    assert html.count('id="person-form"') == 1
    assert html.index("person-header") < html.index('id="roles-title"')
    # Save, Cancel and Delete person close the form; nothing is sticky; no delete for the record.
    form_end = html.index("</form>", html.index('id="person-form"'))
    assert html.index('id="account-title"') < html.index(">Save</button>") < form_end
    assert html.index(">Save</button>") < html.index(">Delete person</a>") < form_end
    assert "page-actions" not in html and "Delete referee record" not in html
    assert html.count(">Save</button>") == 1
    # The one place for each thing.
    assert "Add conflicts" not in html and "Referee experience:" not in html
    assert html.count('id="referee-conflicts-title"') == 1
    assert "---------" not in html and ">Not given<" in html
    assert "Only organizers see this." in html
    assert "was <span" not in html and "Put back" not in html


def test_a_committee_has_save_but_no_delete_and_no_organizer_notes(client_for, tour, volunteer):
    html = _page(client_for, tour, volunteer, "rescue.committee").content.decode()
    assert ">Save</button>" in html and "Delete person" not in html
    assert 'id="notes-title">Preferences and experience' in html
    assert "Organizer notes" not in html and 'id="note-title"' in html


def test_the_header_counts_the_updated_parts(client_for, tour, volunteer):
    _change(volunteer, preferred_roles=[RESCUE_JUDGE, REFEREE], wishes_changed_at=timezone.now())
    _apply(volunteer, details={"application_note": "Second note"})
    page = _page(client_for, tour, volunteer)
    html = page.content.decode()
    assert page.context["update_count"] == 2
    assert "2 fields below show what changed" in html and "Go to the first" in html
    assert re.search(r'<span class="pill warn">Updated</span>', html)


def test_an_applicant_page_says_they_are_waiting(client_for, tour):
    applicant = PersonFactory(
        tournament=tour, status="applied", league_type="rescue", applied_at=timezone.now()
    )
    html = _page(client_for, tour, applicant).content.decode()
    assert "Waiting for approval" in html and "Volunteer applications" in html


def test_the_roles_card_lists_their_wishes_with_the_new_one_marked(client_for, tour, volunteer):
    _change(volunteer, preferred_roles=[RESCUE_JUDGE, REFEREE], wishes_changed_at=timezone.now())
    page = _page(client_for, tour, volunteer)
    wishes = page.context["wishes"]
    assert [(w["role_name"], w["new"]) for w in wishes] == [
        ("Rescue: Judge", False),
        ("Soccer: Referee", True),
    ]
    assert "Their wishes" in page.content.decode()


# -- the referee record follows the role -------------------------------------------------------------


@pytest.fixture
def referee(tour):
    referee = RefereeFactory(tournament=tour, person__user=UserFactory())
    referee.person.email = referee.person.user.email
    referee.person.save(update_fields=["email"])
    assign_role(referee.person, referee_role(tour), by=make_caller("host", tour))
    return referee


def test_saving_without_the_referee_role_deletes_a_record_without_matches(
    host_client, tour, referee
):
    response = post_person_page(host_client, tour, referee.person, assigned_roles=[])

    assert response.status_code == 302
    assert not type(referee).objects.filter(pk=referee.pk).exists()
    assert Person.objects.filter(pk=referee.person.pk).exists()
    assert not referee.person.assignments.exists()


def test_the_role_stays_while_the_referee_has_a_match(host_client, tour, referee):
    league = LeagueFactory(tournament=tour, league_type="soccer")
    start = datetime.datetime.combine(
        tour.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )
    match = MatchFactory(
        stage=StageFactory(league=league),
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )
    MatchRefereeFactory(referee=referee, match=match)

    response = post_person_page(host_client, tour, referee.person, assigned_roles=[])

    assert response.status_code == 400
    assert "cannot be taken away" in response.content.decode()
    assert type(referee).objects.filter(pk=referee.pk).exists()
    assert referee.person.assignments.exists()


# -- the approved tab and the markers ------------------------------------------------------------------


def test_the_approved_tab_decides_nothing_but_the_waiting_tab_still_does(
    client_for, tour, volunteer
):
    waiting = PersonFactory(
        tournament=tour, status="applied", league_type="rescue", applied_at=timezone.now()
    )
    _change(volunteer, preferred_roles=[RESCUE_JUDGE, REFEREE], wishes_changed_at=timezone.now())

    approved = client_for("host").get(
        reverse("tournament:applications_approved", kwargs={"slug": tour.slug})
    )
    html = approved.content.decode()
    row = html[html.index(f'id="person-{volunteer.pk}"') :]
    row = row[: row.index("</tr>")]
    assert "Approve</button>" not in row and ">Save</button>" not in row and "Decline" not in row
    assert 'class="pill warn"' in row and f"/people/{volunteer.pk}/edit/" in row

    pending = client_for("host").get(reverse("tournament:applications", kwargs={"slug": tour.slug}))
    html = pending.content.decode()
    row = html[html.index(f'id="person-{waiting.pk}"') :]
    assert (
        "Approve</button>" in row[: row.index("</tr>")]
        and "Decline</button>" in row[: row.index("</tr>")]
    )


def test_deciding_an_approved_person_changes_nothing(client_for, tour, volunteer):
    _change(volunteer, preferred_roles=[RESCUE_JUDGE, REFEREE], wishes_changed_at=timezone.now())
    before = Person.objects.values().get(pk=volunteer.pk)

    response = client_for("host").post(
        reverse("tournament:application_decide", kwargs={"slug": tour.slug, "pk": volunteer.pk}),
        {"decision": "approve"},
    )

    assert response.status_code == 302
    assert Person.objects.values().get(pk=volunteer.pk) == before


def test_everyone_marks_an_updated_person_inside_the_name_link(client_for, tour, volunteer):
    other = PersonFactory(
        tournament=tour, status="approved", league_type="rescue", last_name="Quiet"
    )
    _apply(volunteer, details={"application_note": "Second note"})
    url = reverse("tournament:people", kwargs={"slug": tour.slug})
    html = client_for("host").get(url).content.decode()
    pattern = rf'<a href="[^"]*/people/{volunteer.pk}/edit/[^"]*#updates">(.*?)</a>'
    link = re.search(pattern, html, re.S)
    assert link and 'class="pill warn" aria-hidden="true">Updated' in link.group(1)
    assert "updated their application since the last decision" in link.group(1)
    quiet = re.search(rf'<a href="[^"]*/people/{other.pk}/edit/[^"]*">(.*?)</a>', html, re.S)
    assert quiet and "Updated" not in quiet.group(1)


def test_a_personal_change_leaves_the_person_unmarked_everywhere(client_for, tour, volunteer):
    _apply(volunteer, details={"age": 44, "languages": "English, French"})
    url = reverse("tournament:people", kwargs={"slug": tour.slug})
    assert "Updated</span>" not in client_for("host").get(url).content.decode()
    approved = reverse("tournament:applications_approved", kwargs={"slug": tour.slug})
    html = client_for("host").get(approved).content.decode()
    assert "Updated</span>" not in html and "(1 updated)" not in html


def test_everyone_marks_a_referee_whose_answers_have_an_open_row_for_those_who_read_them(
    client_for, tour
):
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
    _apply(volunteer, details={"application_note": "Second note"})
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
    # The other tabs say it too.
    waiting = client_for("host").get(reverse("tournament:applications", kwargs={"slug": tour.slug}))
    assert "Approved (1 updated)" in waiting.content.decode()


def test_an_application_row_keeps_the_full_answers_only_for_someone_without_a_record(
    client_for, tour
):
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


def test_person_page_data_posts_what_the_page_holds(host_client, tour, volunteer):
    data = person_page_data(volunteer)
    assert data["age"] == 30 and data["tshirt_size"] == "m" and data["languages"] == "English"
    response = host_client.post(person_url(tour, volunteer), data)
    assert response.status_code == 302
    volunteer.refresh_from_db()
    assert (volunteer.age, volunteer.tshirt_size, volunteer.languages) == (30, "m", "English")
