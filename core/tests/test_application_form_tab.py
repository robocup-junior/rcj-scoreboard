"""The Form tab of Volunteer applications: preview, settings, offered roles and own texts."""

import html
import re

import pytest
from django.test import Client
from django.urls import reverse
from django.utils.translation import trans_real

from core.forms.join import VolunteerForm, wish_choices
from core.forms.volunteer_form_settings import VolunteerFormSettingsForm
from core.models import FormText, JoinLink, PendingToast, Person, Tournament
from core.people.join_links import ensure_default_join_links
from core.tests.factories import LeagueFactory, RoleFactory, UserFactory, make_applicant
from core.tests.volunteer_form_helpers import (
    clear_cache,  # noqa: F401
    sent,
    volunteer,  # noqa: F401
    volunteer_url,
)
from documents.tests.factories import DocumentFactory, ReviewBlockFactory
from tests.helpers import make_caller, roles, shown_form_settings

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def tour(public_tournament):
    public_tournament.other_languages = ["de"]
    public_tournament.asks_dietary = public_tournament.tshirts_enabled = True
    public_tournament.save()
    RoleFactory(tournament=public_tournament, name="Runner")
    RoleFactory(tournament=public_tournament, name="Timekeeper")
    return public_tournament


@pytest.fixture
def organizer(tour):
    client = Client()
    client.force_login(make_caller("host", tour))
    return client


def _save_text(organizer, tour, key, **data):
    url = _url("applications_form_text", tour, key=key)
    form = organizer.get(url).context["form"]
    shown = {name: form[name].value() or "" for name in form.fields}
    return organizer.post(url, {**shown, **data})


def _rows(organizer, tour):
    page = organizer.get(_url("applications_form", tour))
    return [row for card in page.context["text_cards"] for row in card["rows"]]


def test_every_listed_text_replaces_what_the_form_shows(organizer, tour):
    """Two things stay right beside own texts: the times name their zone, and the bed request
    names the card of the days by its title."""
    tour.accommodation_enabled = True
    tour.save()
    rows = _rows(organizer, tour)
    assert len({row.key for row in rows}) == len(rows) > 10
    for i, row in enumerate(rows):
        FormText.objects.create(tournament=tour, key=row.key, text=f"Marker{i}x")
    page = html.unescape(organizer.get(_url("applications_form_preview", tour)).content.decode())
    missing = [row.key for i, row in enumerate(rows) if f"Marker{i}x" not in page]
    assert missing == []
    assert page.count(f"Time zone: {tour.timezone}.") == 2
    assert "When you can help" not in page


@pytest.mark.parametrize(
    "own",
    ["The bus leaves in this zone: Asia/Tokyo.", "The bus uses Time zone: Asia/Tokyo. Be early."],
)
def test_the_built_in_line_of_another_time_zone_is_dropped(organizer, tour, own):
    """An own help text starts as that line, so it keeps the zone of the tournament it was copied
    from. The organizer's own words stay, also those that name a zone."""
    FormText.objects.create(
        tournament=tour, key="arrival_at.help", text=f"Time zone: America/Sao_Paulo. {own}"
    )
    page = html.unescape(organizer.get(_url("applications_form_preview", tour)).content.decode())
    assert f"Time zone: {tour.timezone}. {own}" in page
    assert "Sao_Paulo" not in page


def test_the_preview_has_no_form_and_only_our_own_pages_may_frame_it(organizer, tour):
    preview = organizer.get(_url("applications_form_preview", tour))
    assert preview["X-Frame-Options"] == "SAMEORIGIN"
    body = preview.content.decode()
    main = body[body.index("registration-form") :]
    assert "<form" not in main
    german = organizer.get(_url("applications_form_preview", tour) + "?language=de")
    assert '<html lang="de"' in german.content.decode()
    unknown = organizer.get(_url("applications_form_preview", tour) + "?language=xx")
    assert '<html lang="en"' in unknown.content.decode()


def test_the_preview_leaves_waiting_messages_for_the_next_page(organizer, tour):
    _save_text(organizer, tour, "introduction", text="Welcome")
    user = UserFactory._meta.model.objects.get(pk=organizer.session["_auth_user_id"])
    PendingToast.objects.create(recipient=user, level="info", text="A toast for you")
    session = organizer.session
    session["publish_reminder"] = [{"codes": ["SO-7"], "url": ""}]
    session.save()
    waiting = ("Saved the text.", "A toast for you", "Match SO-7 is cancelled")
    preview = organizer.get(_url("applications_form_preview", tour)).content.decode()
    assert [text for text in waiting if text in preview] == []
    page = organizer.get(_url("applications_form", tour)).content.decode()
    assert [text for text in waiting if text not in page] == []


def test_an_introduction_is_shown_to_someone_new_in_their_language(
    organizer,
    tour,
    client,
    volunteer,  # noqa: F811
):
    response = _save_text(
        organizer,
        tour,
        "introduction",
        text="Welcome <b>all</b>, see https://example.org",
        tr_de_text="Willkommen",
    )
    assert response.status_code == 302
    page = client.get(volunteer_url(tour)).content.decode()
    assert "Welcome &lt;b&gt;all&lt;/b&gt;" in page
    assert 'href="https://example.org"' in page and 'href="#registration-form"' in page
    german = organizer.get(_url("applications_form_preview", tour) + "?language=de")
    assert "Willkommen" in german.content.decode()

    _save_text(organizer, tour, "introduction", reset="1")
    assert not tour.form_texts.exists()
    assert "Welcome" not in client.get(volunteer_url(tour)).content.decode()


def test_the_built_in_text_is_not_stored_and_an_unknown_text_is_not_found(organizer, tour):
    row = _rows(organizer, tour)[0]
    _save_text(organizer, tour, row.key)
    assert not tour.form_texts.exists()
    _save_text(organizer, tour, row.key, text="Our own words")
    assert tour.form_texts.get().text == "Our own words"
    changed = [r.key for r in _rows(organizer, tour) if r.changed]
    assert changed == [row.key]
    _save_text(organizer, tour, row.key, text=row.built_in)
    assert not tour.form_texts.exists()
    unknown = _url("applications_form_text", tour, key="nothing.like-it")
    assert organizer.get(unknown).status_code == 404
    assert organizer.post(unknown, {"text": "x"}).status_code == 404


def test_changing_only_the_main_text_keeps_the_built_in_translation(organizer, tour, monkeypatch):
    german = trans_real.translation("de")._catalog._catalogs[0]
    monkeypatch.setitem(german, "About you", "Über dich")

    def german_preview():
        url = _url("applications_form_preview", tour) + "?language=de"
        return organizer.get(url).content.decode()

    _save_text(organizer, tour, "card.about_you")
    assert not tour.form_texts.exists()
    for text in ("Who you are", "Who are you?"):  # a second change keeps it too
        _save_text(organizer, tour, "card.about_you", text=text)
        assert tour.form_texts.get().text == text
        assert "Über dich" in german_preview()
    _save_text(organizer, tour, "card.about_you", tr_de_text="")
    assert "Who are you?" in german_preview()
    _save_text(organizer, tour, "card.about_you", text="You")  # an emptied box stays empty
    assert "Über dich</h" not in german_preview()

    tour.form_texts.all().delete()
    _save_text(organizer, tour, "card.about_you", tr_de_text="")  # also under the built-in text
    _save_text(organizer, tour, "card.about_you", text="You")
    assert "Über dich</h" not in german_preview()


def test_a_text_the_database_cannot_store_is_refused(organizer, tour):
    refused = _save_text(organizer, tour, "introduction", text="Wel\x00come")
    assert refused.status_code == 400
    assert "text" in refused.context["form"].errors


def test_an_own_help_text_leaves_what_a_link_says_about_offering_to_referee(tour):
    LeagueFactory(tournament=tour, league_type="soccer", abbrev="SO")
    links = ensure_default_join_links(tour, UserFactory())
    link = next(link for link in links if link.enlists_referee)
    FormText.objects.create(tournament=tour, key="leagues.help", text="Our own words")
    form = VolunteerForm(tournament=tour, join_link=link)
    assert form.offer_only
    assert "you join as a volunteer now either way" in form.fields["leagues"].help_text


def test_the_referee_texts_can_be_changed_while_only_a_link_asks_them(organizer, tour):
    LeagueFactory(tournament=tour, league_type="soccer", abbrev="SO")
    for role in tour.roles.exclude(name="Timekeeper"):
        role.on_volunteer_form = False
        role.save()
    assert "organizations.label" not in {row.key for row in _rows(organizer, tour)}
    links = ensure_default_join_links(tour, UserFactory())
    keys = {row.key for row in _rows(organizer, tour)}
    assert "organizations.label" in keys and "leagues.help" not in keys
    _save_text(organizer, tour, "organizations.label", text="Your club")
    link = next(link for link in links if link.enlists_referee)
    assert VolunteerForm(tournament=tour, join_link=link).fields["organizations"].label == (
        "Your club"
    )


def test_the_review_card_is_listed_while_only_a_link_shows_it(organizer, tour):
    league = LeagueFactory(tournament=tour, league_type="rescue", abbrev="RL")
    ReviewBlockFactory(document=DocumentFactory(league=league))
    reviewer = roles(tour, "rescue.reviewer")
    for role in tour.roles.exclude(name="Timekeeper"):
        role.on_volunteer_form = False
        role.save()
    assert "card.review_counts" not in {row.key for row in _rows(organizer, tour)}
    link = JoinLink.create_for(tour, label="Reviewers", auto_approve=True, roles=reviewer)
    assert "card.review_counts" in {row.key for row in _rows(organizer, tour)}
    _save_text(organizer, tour, "card.review_counts", text="Papers for you")
    assert VolunteerForm(tournament=tour, join_link=link).titles["review_counts"] == (
        "Papers for you"
    )


def test_a_join_link_introduces_the_tournament_only_to_someone_new(tour, client, volunteer):  # noqa: F811
    FormText.objects.create(tournament=tour, key="introduction", text="Welcome all")
    link = JoinLink.create_for(
        tour, label="Helpers", auto_approve=True, roles=roles(tour, "soccer.inspector")
    )
    url = reverse("core:join_code", args=[link.code])
    assert "Welcome all" in client.get(url).content.decode()
    make_applicant(tournament=tour, user=volunteer, status="approved")
    page = client.get(url)
    assert "form" in page.context and "Welcome all" not in page.content.decode()


def test_two_organizers_editing_the_same_text_do_not_overwrite_each_other(organizer, tour):
    _save_text(organizer, tour, "introduction", text="First")
    url = _url("applications_form_text", tour, key="introduction")
    stale = organizer.get(url).context["form"]["token"].value()
    _save_text(organizer, tour, "introduction", text="Second")
    refused = organizer.post(url, {"text": "Third", "token": stale})
    assert refused.status_code == 409
    assert f'href="{url}" target="_blank" rel="noopener" data-stale-reload' in (
        refused.content.decode()
    )
    assert organizer.post(url, {"text": "Third", "token": stale, "reset": "1"}).status_code == 409
    assert tour.form_texts.get().text == "Second"

    seen = organizer.get(url).context["form"]["token"].value()
    _save_text(organizer, tour, "introduction", reset="1")
    assert organizer.post(url, {"text": "Third", "token": seen}).status_code == 409
    assert not tour.form_texts.exists()


def test_an_unticked_role_is_not_offered_but_a_wish_for_it_stays(
    organizer,
    tour,
    client,
    volunteer,  # noqa: F811
):
    runner = tour.roles.get(name="Runner")
    keeper = tour.roles.get(name="Timekeeper")
    assert client.post(volunteer_url(tour), sent(runner)).status_code == 302
    offered = shown_form_settings(organizer.get(_url("applications_form", tour)))
    left = [pk for pk in offered["offered_roles"] if str(pk) != str(runner.pk)]
    url = _url("applications_form_settings", tour)
    assert organizer.post(url, {**offered, "offered_roles": left}).status_code == 302
    runner.refresh_from_db()
    keeper.refresh_from_db()
    assert (runner.on_volunteer_form, keeper.on_volunteer_form) == (False, True)
    page = Client().get(volunteer_url(tour), {"guest": "1"})
    names = re.sub(r"\s+", " ", str(page.context["form"]["wish_roles"]))
    assert "Timekeeper" in names and "Runner" not in names
    client.force_login(UserFactory())
    late = client.post(volunteer_url(tour), sent(runner))
    assert late.context["form"].errors["wish_roles"] == [
        "A role you picked is not offered any more. Check your wishes."
    ]
    client.force_login(volunteer)

    token = client.get(volunteer_url(tour)).context["form"]["token"].value()
    again = sent(runner, application_note="Changed", token=token)
    assert client.post(volunteer_url(tour), again).status_code == 302
    person = Person.objects.get(tournament=tour, user=volunteer)
    assert person.application_note == "Changed"
    assert [wish["role_name"] for wish in person.preferred_roles] == ["Runner"]

    # At least one role stays offered. The refused page keeps the draft and its token.
    fresh = shown_form_settings(organizer.get(_url("applications_form", tour)))
    draft = {**fresh, "availability_days_before": "3", "offered_roles": []}
    refused = organizer.post(url, draft)
    assert refused.status_code == 400
    form = refused.context["settings_form"]
    assert list(form.errors) == ["offered_roles"]
    assert form["availability_days_before"].value() == "3"
    assert form["token"].value() == fresh["token"]
    assert f'name="next" value="{url}"' not in refused.content.decode()  # it only takes posts
    keeper.refresh_from_db()
    tour.refresh_from_db()
    assert keeper.on_volunteer_form and tour.availability_days_before != 3

    # The page loaded before the first save is refused.
    refused = organizer.post(url, offered)
    assert refused.status_code == 409


def test_a_role_unticked_while_the_settings_page_is_built_is_not_ticked_again(tour):
    form = VolunteerFormSettingsForm(instance=tour)
    ticks = form["offered_roles"].value()
    runner = tour.roles.get(name="Runner")
    runner.on_volunteer_form = False
    runner.save()
    shown = {name: form[name].value() for name in form.fields}  # reads the token only now
    assert runner.pk in ticks and shown["offered_roles"] == ticks
    assert VolunteerFormSettingsForm(shown, instance=Tournament.objects.get(pk=tour.pk)).stale


def test_the_form_offers_every_role_once_the_last_ticked_one_is_deleted(organizer, tour):
    for role in tour.roles.exclude(name="Timekeeper"):
        role.on_volunteer_form = False
        role.save()
    assert [r.name for r in wish_choices(tour)] == ["Timekeeper"]
    keeper = tour.roles.get(name="Timekeeper")
    organizer.post(_url("role_delete", tour, pk=keeper.pk))
    assert not tour.roles.filter(name="Timekeeper").exists()
    names = {role.name for role in wish_choices(tour)}
    assert "Runner" in names
    page = organizer.get(_url("applications_form", tour))
    assert len(shown_form_settings(page)["offered_roles"]) == len(names)


def test_the_tab_is_there_for_organizers_only(tour):
    committee = Client()
    committee.force_login(make_caller("soccer.committee", tour))
    page = committee.get(_url("applications", tour))
    assert "Form" not in [tab["label"] for tab in page.context["tabs"]]
