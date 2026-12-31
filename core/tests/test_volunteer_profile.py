"""The profile page (issue #848): what new applications start with, when an application writes
back to it, and the filters by region and age."""

import datetime
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from core.forms.referee_card import card_initial
from core.models import JoinLink, Person
from core.people.applications import Guest, Rejected, record_application
from core.people.approval_models import ApprovalMode
from core.people.approvers import deciding_regions, loc_regions
from core.people.drafts import save_draft
from core.people.onsite_models import NoShow
from core.people.profile import VolunteerProfile, keep_answers, profile_answers, save_profile
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TournamentFactory,
    UserFactory,
    loc_member,
    make_applicant,
)
from core.tests.volunteer_form_helpers import TICK, sent, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("by_hand", [True, False])
def test_someone_added_by_hand_is_pointed_to_their_profile(
    client, volunteer, public_tournament, by_hand
):
    person = make_applicant(tournament=public_tournament, user=volunteer, status="approved")
    if by_hand:
        person.applied_at = None
        person.save(update_fields=["applied_at"])

    html = client.get(volunteer_url(public_tournament)).content.decode()

    assert ("data-profile-hint" in html) is by_hand


PAGE = "/profile/"
ABOUT = {"about": "I coach a team.", "gender": "female", "region": "austria", "languages": ["de"]}


def _applications(client, tournament, **query):
    url = reverse("tournament:applications", kwargs={"slug": tournament.slug})
    page = client.get(url, query)
    assert page.status_code == 200
    return page.content.decode()


def test_the_profile_is_saved_and_deleted(client, volunteer):
    VolunteerProfile.objects.all().delete()
    assert not client.get(PAGE).context["has_profile"]
    names = {"first_name": "Ada", "last_name": "Lovelace"}
    client.post(PAGE, {**names, **ABOUT, "birth_year": "1995", "email": "other@example.test"})
    email = volunteer.email
    volunteer.refresh_from_db()
    assert (volunteer.first_name, volunteer.last_name, volunteer.email) == (
        "Ada",
        "Lovelace",
        email,
    )
    assert profile_answers(volunteer)["region"] == "austria"
    assert profile_answers(volunteer)["birth_year"] == 1995
    page = client.get(PAGE)
    assert page.context["has_profile"] and page.context["form"]["languages"].value() == ["de"]

    client.post(PAGE, {**names, "birth_year": "95"})  # not a year: nothing is saved
    assert profile_answers(volunteer)["birth_year"] == 1995

    client.post(PAGE, {"delete": "1"})
    volunteer.refresh_from_db()
    assert not VolunteerProfile.objects.exists()
    assert volunteer.first_name == "Ada"


def test_a_country_in_no_region_is_an_answer_that_no_loc_decides_for(client, volunteer):
    """Stored as Global, which is also the region of international tournaments."""
    event = TournamentFactory(
        approval_mode="international", accept_volunteer_requests=True, is_public=True
    )
    group = event.approval_groups.create(name="LOC", region="global")  # from before
    member = PersonFactory(tournament=event, user=UserFactory(), status="approved").user
    group.members.create(user=member)
    client.post(PAGE, {**ABOUT, "first_name": "Ada", "last_name": "Byron", "region": "global"})
    form = client.get(volunteer_url(event)).context["form"]
    rows = {str(question): answer for question, answer in form.profile_rows}
    assert rows["Region"] == "My country is not listed"
    assert rows["What other languages do you speak?"] == "German", "names, not codes"
    person = make_applicant(tournament=event, user=volunteer, region="global")
    assert person.get_region_display() == "Country not listed"
    assert deciding_regions(event) == loc_regions(member, event) == frozenset()
    card = card_initial(Person(referee_answers={"regions": ["global", "france"]}))
    assert (card["home_region"], card["other_regions"]) == ("global", ["france"])


@pytest.mark.parametrize("answer", ["", "vegan"])
def test_the_dietary_questions_are_asked_until_they_were_answered_once(
    client, volunteer, public_tournament, answer
):
    """A profile from before they were asked, or made where they are not, says nothing of them."""
    public_tournament.asks_dietary = True
    public_tournament.save()
    role = RoleFactory(tournament=public_tournament, name="Runner")
    url = volunteer_url(public_tournament)
    asked = {"dietary", "dietary_note", "other_limitations"}
    assert asked <= set(client.get(url).context["form"].fields)
    typed = {**TICK, **wishes(role), "dietary": [answer] if answer else [], "dietary_note": ""}
    assert client.post(url, typed).status_code == 302
    Person.objects.all().delete()
    assert not asked & set(client.get(url).context["form"].fields)
    assert profile_answers(volunteer)["dietary"] == ([answer] if answer else [])


@pytest.mark.parametrize("action", [{}, {"delete": "1"}])
def test_an_older_page_neither_overwrites_nor_deletes_newer_answers(client, volunteer, action):
    page = {**ABOUT, "first_name": "Grace", "last_name": "Hopper"}
    page["token"] = client.get(PAGE).context["form"]["token"].value()
    assert client.post(PAGE, {**page, "region": "france"}).status_code == 302
    refused = client.post(PAGE, {**page, **action})
    assert refused.status_code == 409
    assert refused.context["form"]["region"].value() == "austria"  # still there to compare
    assert profile_answers(volunteer)["region"] == "france"


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks")
@pytest.mark.sweep
def test_two_first_applications_at_once_both_keep_their_answers():
    user = UserFactory()

    def second():
        try:
            with transaction.atomic():
                keep_answers(user, {"retain_data": True, "region": "france"})
        finally:
            connection.close()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            keep_answers(user, {"retain_data": True, "region": "austria"})
            waiting = pool.submit(second)
            with pytest.raises(TimeoutError):
                waiting.result(timeout=1)
        waiting.result(timeout=10)
    assert profile_answers(user)["region"] == "france"


def _on_day(tournament, birth_year):
    return tournament.start_date.year - birth_year


@pytest.mark.parametrize("through_link", [False, True])
def test_the_profile_comes_first_and_the_application_asks_only_the_rest(
    client, volunteer, public_tournament, through_link
):
    role = RoleFactory(tournament=public_tournament, name="Runner")
    VolunteerProfile.objects.all().delete()
    url = volunteer_url(public_tournament)
    if through_link:
        link = JoinLink.create_for(public_tournament, label="Helpers", roles=[role])
        url = reverse("core:join_code", args=[link.code])
    first = client.get(url)
    assert first.status_code == 302 and first.url.startswith(PAGE)
    page = client.get(first.url)
    assert page.context["next_url"] == url and "your-data" not in page.content.decode()
    names = {"first_name": "Ada", "last_name": "Byron"}
    saved = client.post(PAGE, {**names, **ABOUT, "birth_year": "1995", "next": url})
    assert saved.url == url

    form = client.get(url).context["form"]
    assert not {"first_name", "last_name", "gender", "region", "languages"} & set(form.fields)
    # The profile left these open: still asked, so the organizers get every answer they ask for.
    assert {"english_proficiency", "tshirt_size", "dietary"} & set(form.fields) >= {
        "english_proficiency",
        "tshirt_size",
    }
    assert form["age"].value() == _on_day(public_tournament, 1995)

    answers = {**TICK, **wishes(role), "age": "31", "tshirt_size": "m"}
    response = client.post(url, answers)
    assert response.status_code == 302, response.context["form"].errors
    person = Person.objects.get(user=volunteer)
    assert (person.first_name, person.region, person.languages) == ("Ada", "austria", "de")
    assert (person.age, person.tshirt_size) == (31, "m")
    # What was still open is kept for the next time; the year of birth is not corrected.
    kept = profile_answers(volunteer)
    assert (kept["tshirt_size"], kept["birth_year"], kept["region"]) == ("m", 1995, "austria")


def test_a_sent_application_and_the_profile_do_not_change_each_other(
    client, volunteer, public_tournament
):
    role = RoleFactory(tournament=public_tournament, name="Runner")
    profile = VolunteerProfile.objects.get(user=volunteer)
    profile.region = "austria"
    profile.save()
    client.post(volunteer_url(public_tournament), {**TICK, **wishes(role)})
    form = client.get(volunteer_url(public_tournament)).context["form"]
    assert form["region"].value() == "austria"  # the application's own copy, all of it
    changed = {**ABOUT, "region": "france", "token": form["token"].value()}
    client.post(volunteer_url(public_tournament), sent(role, **changed))
    assert Person.objects.get(user=volunteer).region == "france"
    assert profile_answers(volunteer)["region"] == "austria"
    client.post(
        PAGE, {"first_name": "Grace", "last_name": "Hopper", "region": "italy", "about": "Me"}
    )
    assert Person.objects.get(user=volunteer).region == "france"


def test_every_tournament_has_its_card_and_the_old_page_leads_to_it(
    client, volunteer, public_tournament
):
    other = TournamentFactory(name="Other Cup")
    for tournament in (public_tournament, other):
        make_applicant(tournament=tournament, user=volunteer)
    make_applicant(tournament=TournamentFactory(name="Not Mine"), user=UserFactory())
    page = client.get(PAGE)
    assert {row["tournament"] for row in page.context["sections"]} == {public_tournament, other}
    old = reverse("tournament:volunteer_data", kwargs={"slug": other.slug})
    response = client.get(old)
    assert response.url == f"{PAGE}#data-{other.slug}"
    assert f'id="data-{other.slug}"' in page.content.decode()


def test_a_declined_applicant_of_a_private_tournament_gets_no_link_to_it(client, volunteer):
    private = TournamentFactory(name="Private Cup", is_public=False)
    person = make_applicant(tournament=private, user=volunteer)
    link = f'href="{volunteer_url(private)}"'
    assert link in client.get(PAGE).content.decode()
    person.status = Person.Status.DECLINED
    person.save()
    page = client.get(PAGE).content.decode()
    assert "Private Cup" in page and link not in page
    assert client.get(volunteer_url(private)).status_code == 404


def test_the_applications_are_filtered_by_region_and_by_age(admin_client, public_tournament):
    make_applicant(tournament=public_tournament, first_name="Annika", region="austria", age=17)
    make_applicant(tournament=public_tournament, first_name="Gisela", region="germany", age=30)
    make_applicant(tournament=public_tournament, first_name="Nobuko", age=None)

    def shown(**query):
        html = _applications(admin_client, public_tournament, **query)
        return [name for name in ("Annika", "Gisela", "Nobuko") if name in html]

    assert shown() == ["Annika", "Gisela", "Nobuko"]
    assert shown(region="austria") == ["Annika"]
    assert shown(region=["germany", "none"]) == ["Gisela", "Nobuko"]
    assert shown(age="under-18") == ["Annika"]
    assert shown(age="30-49") == ["Gisela"]
    assert shown(age="none") == ["Nobuko"]


def test_a_draft_from_before_the_profile_takes_what_it_left_open(
    client, volunteer, public_tournament
):
    """And a question left blank in a new application keeps its answer in the profile."""
    role = RoleFactory(tournament=public_tournament, name="Runner")
    save_draft(public_tournament, volunteer, {"region": "", "tshirt_size": "m"})
    save_profile(volunteer, {"region": "austria", "languages": ["de"]})
    form = client.get(volunteer_url(public_tournament)).context["form"]
    assert "region" not in form.fields and form["tshirt_size"].value() == "m"
    client.post(volunteer_url(public_tournament), {**TICK, **wishes(role), "region": ""})
    assert Person.objects.get(user=volunteer).status == "applied"
    assert profile_answers(volunteer)["region"] == "austria"


def test_a_guest_cannot_leave_a_second_application_nobody_can_open(public_tournament):
    make_applicant(tournament=public_tournament, user=UserFactory(email="ada@example.test"))
    with pytest.raises(Rejected), transaction.atomic():
        record_application(
            public_tournament, Guest("ada@example.test"), first_name="Ada", last_name="L"
        )
    assert public_tournament.people.count() == 1


@pytest.mark.parametrize("ends", ["shown", "deleted", "no account"])
def test_earlier_tournaments_and_no_shows_follow_the_profile(
    volunteer, tournament, host_client, client_for, ends
):
    """Whoever reads the application sees the public ones; organizers and the LOC also where
    someone did not show up, with the reason, organizers at private ones too. The volunteer sees all their tournaments and no
    no-show. Deleting the profile deletes it, and without an account it stays there."""
    before = tournament.start_date - datetime.timedelta(days=400)
    dates = {"start_date": before, "end_date": before}
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save()
    VolunteerProfile.objects.get_or_create(user=volunteer)
    dates["is_public"] = True
    helped, missed = TournamentFactory(name="Helped", **dates), TournamentFactory(**dates)
    PersonFactory(tournament=helped, user=volunteer)
    gone = PersonFactory(
        tournament=missed,
        user=None if ends == "no account" else volunteer,
        email=volunteer.email,
        status=Person.Status.WITHDRAWN,
    )
    late = PersonFactory(
        tournament=TournamentFactory(**dates), user=volunteer, status=Person.Status.WITHDRAWN
    )
    NoShow.objects.create(person=gone, reason="Overslept", told_us=False, had_account=True)
    # Recorded when they had no account: it stays there, although they have signed in since.
    NoShow.objects.create(person=late, reason="No answer", told_us=False)
    private = TournamentFactory(name="Private", **{**dates, "is_public": False})
    PersonFactory(tournament=private, user=volunteer)
    hidden = PersonFactory(
        tournament=TournamentFactory(**{**dates, "is_public": False}),
        user=volunteer,
        status=Person.Status.WITHDRAWN,
    )
    NoShow.objects.create(person=hidden, reason="Missed the train", told_us=True, had_account=True)
    league = LeagueFactory(tournament=tournament, league_type="rescue")
    make_applicant(tournament=tournament, user=volunteer, group_league=league)
    own = Client()
    own.force_login(volunteer)
    page = own.get(PAGE)
    assert [row.tournament for row in page.context["earlier"]] == [helped, private]
    assert "Overslept" not in page.content.decode()
    if ends == "deleted":
        own.post(PAGE, {"delete": "1", "token": page.context["form"].initial["token"]})

    def read(reader, tab):
        url = reverse(f"tournament:{tab}", kwargs={"slug": tournament.slug})
        [person] = reader.get(url).context["people"]
        return len(person.earlier_tournaments), [row.reason for row in person.earlier_no_shows]

    loc = Client()
    loc.force_login(loc_member(tournament))
    known = 0 if ends == "deleted" else 1
    reasons = ["Overslept"] if ends == "shown" else []
    private_too = [] if ends == "deleted" else [*reasons, "Missed the train"]
    seen, at_host = read(host_client, "applications_committee")
    assert (seen, sorted(at_host)) == (known, sorted(private_too))
    assert read(loc, "applications_committee") == (known, reasons)
    assert read(client_for("rescue.committee"), "applications") == (known, [])
    assert NoShow.objects.exists() == (ends != "deleted")
