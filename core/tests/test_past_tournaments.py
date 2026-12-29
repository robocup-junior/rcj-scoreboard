"""Which RoboCup tournaments somebody has been to (#850): the field, the pages, the site's list."""

import datetime
from importlib import import_module

import pytest
from django.apps import apps
from django.http import QueryDict
from django.urls import reverse

from core.forms.profile import ProfileForm
from core.models import JoinLink, PastTournament, Person
from core.people.applications import record_application
from core.people.profile import VolunteerProfile
from core.tests.factories import (
    PastTournamentFactory,
    PersonFactory,
    RoleFactory,
    UserFactory,
    make_applicant,
    past_entry,
)
from core.tests.retract_helpers import signed_in
from core.tests.volunteer_form_helpers import sent, volunteer_url

pytestmark = pytest.mark.django_db

LISTED = "RoboCup 2023 - Sampletown"


def _clean(**answer):
    data = QueryDict(mutable=True)
    data.setlist("past_tournaments", answer.pop("chosen", []))
    for part, value in answer.items():
        data[f"past_tournaments_{part}"] = value
    form = ProfileForm(data)
    form.is_valid()
    return form.cleaned_data.get("past_tournaments"), form.errors.get("past_tournaments"), form


def test_the_answer_keeps_what_was_chosen_and_one_of_your_own():
    PastTournamentFactory(name=LISTED, year=2023)
    chosen = ["", f"organizer|2023|{LISTED}", "participant|2019|Gone From The List", "junk", "a|b"]
    answer, errors, form = _clean(chosen=chosen, name=" Own  Open ", year="2024", role="volunteer")
    assert errors is None
    assert answer == [
        past_entry("Own Open", 2024, "volunteer"),
        past_entry(LISTED, 2023, "organizer"),
        past_entry("Gone From The List", 2019, "participant"),
    ]
    html = str(form["past_tournaments"])
    for value in chosen[1:3]:
        assert f'value="{value}" selected' in html
    assert 'value=" Own' not in html and 'value="Own  Open"' in html  # typed, still in its row


@pytest.mark.parametrize(
    "own",
    [
        {"name": "Own Open"},
        {"year": "2024"},
        {"name": "Own Open", "year": "1996"},
        {"name": "Own Open", "year": str(datetime.date.today().year + 1)},
        {"name": "Own Open", "year": "\u0662\u0660\u0662\u0664"},
        {"name": "x" * 121, "year": "2024"},
        {"name": "Own Open", "year": "2024", "role": "winner"},
    ],
)
def test_an_incomplete_tournament_of_your_own_is_refused(own):
    answer, errors, _ = _clean(**own)
    assert answer is None and len(errors) == 1


def test_a_saved_draft_is_compared_with_what_is_posted():
    _, _, form = _clean(chosen=[f"organizer|2023|{LISTED}"], name="Own Open", year="2024")
    field, draft = form.fields["past_tournaments"], form["past_tournaments"].value()
    assert not field.has_changed(draft, draft)
    assert field.has_changed(draft, {**draft, "entries": []})


def test_a_tournament_of_a_later_year_is_not_offered():
    PastTournamentFactory(name="Sample Future Cup", year=datetime.date.today().year + 1)
    PastTournamentFactory(name="Sample Past Cup", year=2024)
    html = str(ProfileForm()["past_tournaments"])
    assert "Sample Past Cup" in html and "Sample Future Cup" not in html


def test_an_application_saves_the_answer_and_its_deciders_read_it(public_tournament, admin_user):
    user = UserFactory()
    answer = [f"volunteer|2023|{LISTED}", "participant|2022|RoboCup Elsewhere"]
    response = signed_in(user).post(
        volunteer_url(public_tournament),
        sent(RoleFactory(tournament=public_tournament), past_tournaments=answer, retain_data="on"),
    )
    assert response.status_code == 302
    entries = [past_entry(LISTED, 2023), past_entry("RoboCup Elsewhere", 2022, "participant")]
    person = Person.objects.get(user=user)
    assert person.past_tournaments == entries and person.tournaments_worked == 1
    assert VolunteerProfile.objects.get(user=user).past_tournaments == entries
    url = reverse("tournament:applications", kwargs={"slug": public_tournament.slug})
    html = signed_in(admin_user).get(url).content.decode()
    assert f"{LISTED}: Volunteer" in html
    assert "RoboCup Elsewhere (2022): Participant" in html


def test_an_approved_volunteer_can_empty_the_list(public_tournament):
    user, role = UserFactory(), RoleFactory(tournament=public_tournament)
    entries = [past_entry(LISTED, 2023)]
    person = make_applicant(
        tournament=public_tournament,
        user=user,
        status="approved",
        past_tournaments=entries,
        region="austria",
    )
    # A join link's form starts from what is stored, so sending it untouched keeps it.
    link = JoinLink.create_for(public_tournament, label="Volunteers")
    page = signed_in(user).get(reverse("core:join_code", args=[link.code]))
    assert page.context["form"].initial["past_tournaments"] == entries
    assert page.context["form"]["region"].value() == "austria"
    names = {"first_name": person.first_name, "last_name": person.last_name}
    answers = {"past_tournaments": []}
    record_application(public_tournament, user, **names, wishes=[role], details=answers)
    person.refresh_from_db()
    assert person.past_tournaments == []


def test_the_form_of_somebody_added_by_hand_starts_from_what_is_stored(public_tournament):
    """An accepted volunteer's empty answer clears what is stored, so the form has to show it."""
    public_tournament.asks_dietary = True
    public_tournament.save()
    user, entries = UserFactory(), [past_entry(LISTED, 2023)]
    person = PersonFactory(
        tournament=public_tournament,
        user=None,
        email=user.email,
        past_tournaments=entries,
        dietary=["vegan"],
        region="germany",
        travelling_with_team=True,
        team_name="Sample Bots",
    )
    of_profile = [past_entry("RoboCup Elsewhere", 2022, "participant")]
    VolunteerProfile.objects.create(user=user, past_tournaments=of_profile, region="croatia")

    def shown(name):
        page = signed_in(user).get(volunteer_url(public_tournament))
        return page.context["form"][name].value()

    assert shown("past_tournaments") == entries
    assert shown("dietary") == ["vegan"]
    assert shown("region") == "germany"
    assert shown("travelling_with_team") is True and shown("team_name") == "Sample Bots"
    person.past_tournaments = []
    person.save()
    assert shown("past_tournaments") == of_profile  # nothing stored that the profile replaces


def test_names_the_database_keeps_apart_are_apart_in_the_form_too():
    for name in ("Cup Straße", "Cup STRASSE"):
        PastTournamentFactory(name=name, year=2019)
    both = [past_entry("Cup Straße"), past_entry("Cup STRASSE")]
    page = str(ProfileForm(initial={"past_tournaments": both})["past_tournaments"])
    assert "Cup Straße" in page and "Cup STRASSE" in page


def test_site_admins_keep_the_list(admin_client, client):
    listing = reverse("core:past_tournament_list")
    admin_client.post(
        reverse("core:past_tournament_create"), {"name": "Sample Cup", "year": "2024"}
    )
    past = PastTournament.objects.get(name="Sample Cup")
    twice = admin_client.post(
        reverse("core:past_tournament_create"), {"name": "SAMPLE cup", "year": "2024"}
    )
    assert twice.context["form"].errors
    edit = reverse("core:past_tournament_edit", args=[past.pk])
    admin_client.post(edit, {"name": "Sample Open", "year": "2023"})
    assert "Sample Open" in admin_client.get(listing).content.decode()
    delete = reverse("core:past_tournament_delete", args=[past.pk])
    assert signed_in(UserFactory()).post(delete).status_code == 403
    admin_client.post(delete)
    assert not PastTournament.objects.filter(pk=past.pk).exists()


def test_the_migration_fills_the_list_with_plausible_years():
    migration = import_module("core.migrations.0026_profile_and_past_tournaments")
    assert len(migration.PAST) == len(set(migration.PAST)) == PastTournament.objects.count()
    assert all(str(year) in name for year, name in migration.PAST)
    assert apps.get_model("core", "PastTournament") is PastTournament


def test_the_migration_merges_ticks_that_differ_only_in_case():
    migration = import_module("core.migrations.0026_profile_and_past_tournaments")
    ticked = [("Cup", 2019), ("CUP", 2019), ("Cup", 2020), ("Alpha", 2019)]
    assert migration.as_answer(ticked) == [
        past_entry("Cup", 2020),
        past_entry("Alpha", 2019),
        past_entry("Cup", 2019),
    ]
