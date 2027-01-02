"""The sign-up pages in another language: what is translated, and what stays as it is stored."""

from string import Template

import pytest
from django.utils import translation

from core.forms.spoken import SpokenLanguagesField
from core.models import MailTemplate, OutboundEmail
from core.people.models import REFEREE_WISH, VOLUNTEER_WISH, Person, RoleAssignment
from core.people.names import _BUILT_IN, shown_role_name
from core.people.service import REFEREE_ROLE, referee_role
from core.people.spoken import join_languages, language_choices, language_names
from core.roles import ROLES
from core.tests.factories import PersonFactory, RoleFactory, UserFactory
from core.tests.volunteer_form_helpers import sent, volunteer_url


@pytest.fixture
def german(client):
    user = UserFactory(first_name="Grace", last_name="Hopper", language="de")
    client.force_login(user)
    return user


def test_spoken_languages_are_stored_the_same_whatever_language_they_are_picked_in():
    assert join_languages(["en", "Elvish", "de"]) == "de, en, Elvish"
    assert language_names("de, en, Elvish") == "German, English, Elvish"
    with translation.override("de"):
        assert language_names("de, en, Elvish") == "Deutsch, Englisch, Elvish"
        names = [name for _code, name in language_choices()]
    assert names.index("Dänisch") < names.index("Deutsch") < names.index("Englisch")


def test_languages_stored_by_their_english_names_are_read_as_codes():
    assert language_names("German, Elvish") == "German, Elvish"
    field = SpokenLanguagesField()
    field.offer_stored("English, Elvish")
    assert [code for code, _name in field.choices if code in ("English", "Elvish")] == ["Elvish"]
    assert field.prepare_value("English, Elvish") == ["en", "Elvish"]
    assert field.clean(["English", "de"]) == "de, en"  # a draft, or a page opened earlier


def test_every_built_in_role_name_can_be_translated():
    roles = {role.display_label for role in ROLES.values()}
    assert set(_BUILT_IN) == {REFEREE_ROLE, REFEREE_WISH, VOLUNTEER_WISH, *roles}
    with translation.override("de"):
        assert shown_role_name("Rescue: Document reviewer") != "Rescue: Document reviewer"
        assert shown_role_name("Rescue ref") == "Rescue ref"


@pytest.mark.django_db
def test_the_sidebar_names_the_role_in_the_readers_language(
    client, german, public_tournament, monkeypatch
):
    person = PersonFactory(tournament=public_tournament, user=german)
    RoleAssignment.objects.create(
        person=person, role=public_tournament.roles.get(name="Rescue judge")
    )
    monkeypatch.setitem(_BUILT_IN, "Rescue judge", "Rescue: Jury")
    page = client.get(volunteer_url(public_tournament)).content.decode()
    assert "Grace Hopper · Rescue: Jury" in page


@pytest.mark.django_db
def test_applying_in_german_stores_and_mails_english(client, german, public_tournament):
    referee = referee_role(public_tournament)
    renamed = RoleFactory(tournament=public_tournament, name="Runner")
    page = client.get(volunteer_url(public_tournament)).content.decode()
    assert '<html lang="de">' in page and "Runner" in page

    answers = sent(referee, renamed, languages=["en", "de"])
    response = client.post(volunteer_url(public_tournament), answers)
    assert response.status_code == 302
    person = Person.objects.get(user=german)
    assert [wish["role_name"] for wish in person.preferred_roles] == [REFEREE_WISH, "Runner"]
    mail = OutboundEmail.objects.get(to_email=german.email)
    saved = MailTemplate.objects.get(
        tournament=public_tournament, purpose=MailTemplate.Purpose.APPLICATION_RECEIVED
    )
    wanted = {"tournament_name": public_tournament.name}
    assert mail.subject == Template(saved.subject).substitute(wanted)
