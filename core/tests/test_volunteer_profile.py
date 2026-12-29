"""The profile page (issue #848): what new applications start with, when an application writes
back to it, and the filters by region and age."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, transaction
from django.urls import reverse

from core.models import Person
from core.people.profile import VolunteerProfile, keep_answers, profile_answers
from core.tests.factories import (
    RoleFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
)
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import sent, volunteer_url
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
ABOUT = {"gender": "female", "region": "austria", "age": "31", "languages": ["de"]}


def _applications(client, tournament, **query):
    url = reverse("tournament:applications", kwargs={"slug": tournament.slug})
    page = client.get(url, query)
    assert page.status_code == 200
    return page.content.decode()


def test_the_profile_is_saved_and_deleted(client, volunteer):
    assert not client.get(PAGE).context["has_profile"]
    names = {"first_name": "Ada", "last_name": "Lovelace"}
    client.post(PAGE, {**names, **ABOUT, "email": "other@example.test"})
    email = volunteer.email
    volunteer.refresh_from_db()
    assert (volunteer.first_name, volunteer.last_name, volunteer.email) == (
        "Ada",
        "Lovelace",
        email,
    )
    assert profile_answers(volunteer)["region"] == "austria"
    assert profile_answers(volunteer)["age"] == 31
    page = client.get(PAGE)
    assert page.context["has_profile"] and page.context["form"]["languages"].value() == ["de"]

    client.post(PAGE, {**names, "age": "4"})  # too young to be an age: nothing is saved
    assert profile_answers(volunteer)["age"] == 31

    client.post(PAGE, {"delete": "1"})
    volunteer.refresh_from_db()
    assert not VolunteerProfile.objects.exists()
    assert volunteer.first_name == "Ada"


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


@pytest.mark.parametrize("has_profile", [True, False])
@pytest.mark.parametrize("retain", [True, False])
def test_a_new_application_writes_back_when_it_may(
    client, volunteer, public_tournament, has_profile, retain
):
    role = RoleFactory(tournament=public_tournament, name="Runner")
    if has_profile:
        VolunteerProfile.objects.create(user=volunteer, region="germany", tshirt_size="m")
    page = client.get(volunteer_url(public_tournament))
    assert page.context["form"]["region"].value() == ("germany" if has_profile else "")
    assert page.context["starts_profile"] is not has_profile
    client.post(
        volunteer_url(public_tournament),
        sent(role, **ABOUT, **({"retain_data": "on"} if retain else {})),
    )
    assert Person.objects.get(user=volunteer).region == "austria"
    kept = profile_answers(volunteer).get("region")
    assert kept == ("austria" if has_profile or retain else None)

    # Changing the sent application is about this tournament only, and so is the profile.
    token = client.get(volunteer_url(public_tournament)).context["form"]["token"].value()
    changed = {**ABOUT, "region": "france", "token": token}
    client.post(volunteer_url(public_tournament), sent(role, **changed))
    assert Person.objects.get(user=volunteer).region == "france"
    assert profile_answers(volunteer).get("region") == kept
    if kept:
        client.post(PAGE, {"first_name": "Grace", "last_name": "Hopper", "region": "italy"})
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
