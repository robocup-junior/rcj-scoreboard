"""The texts organizers write in several languages (Shape 62): the forms that edit them, when a
translation is out of date, and what a volunteer who reads German sees."""

import pytest
from django.urls import reverse
from django.utils import translation

from core.forms.tournament import TournamentCreateForm
from core.i18n import content
from core.models import JoinLink, PrivacyNotice, Qualification
from core.people.accommodation_models import AccommodationBlock
from core.people.consent import (
    BUILT_IN_NOTICE,
    NOTICE_TOO_LONG,
    confirmed_current,
    consent_record,
    current_notice,
    own_notice,
    record_answers,
    save_notice,
    shown_text,
)
from core.people.names import shown_role
from core.people.notice_mail import mail_notice_change, notice_mail_recipients
from core.setup.copy_tournament import copy_setup
from core.tests.factories import RoleFactory, TournamentFactory, UserFactory, make_applicant
from core.tests.qualification_helpers import level_rows
from core.tests.volunteer_form_helpers import sent, volunteer_url
from tests.helpers import unchanged_post

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _de(**texts):
    """German translations, each ``field=(text, source)``."""
    return {"de": {name: {"text": text, "source": made} for name, (text, made) in texts.items()}}


def _posted(form, **changes):
    """What the browser sends for ``form`` as it was shown, with ``changes``."""
    return {**unchanged_post(form), **changes}


def _state(form):
    """Whether the form says that German texts are missing, and that some are out of date."""
    (german,) = form.translation_languages
    return german["missing"], german["outdated"]


@pytest.fixture
def written(public_tournament):
    """A tournament written in English and German."""
    public_tournament.other_languages = ["de"]
    public_tournament.save(update_fields=["other_languages"])
    return public_tournament


@pytest.fixture
def role(written):
    return RoleFactory(tournament=written, name="Runner", description="Runs.")


def test_a_translation_is_out_of_date_until_someone_updates_or_confirms_it(
    host_client, written, role
):
    url = _url("role_edit", written, pk=role.pk)

    def save(**changes):
        response = host_client.post(url, _posted(host_client.get(url).context["form"], **changes))
        assert response.status_code == 302, response.context["form"].errors
        role.refresh_from_db()

    def german():
        with translation.override("de"):
            return shown_role(role)

    assert _state(host_client.get(url).context["form"]) == (True, False)
    save(tr_de_name="Läufer", tr_de_description="Läuft.")
    assert german() == "Läufer"
    assert _state(host_client.get(url).context["form"]) == (False, False)

    # The main text changes and nobody touches the translation.
    save(name="Courier")
    assert german() == "Courier"
    form = host_client.get(url).context["form"]
    assert _state(form) == (False, True)
    assert form.translation_languages[0]["rows"][0]["source"] == "Runner"

    save(fits_de_name="on")
    assert german() == "Läufer"
    save(name="Messenger", tr_de_name="Bote")
    assert german() == "Bote"
    save(tr_de_name="")
    assert german() == "Messenger"
    assert role.translations == _de(description=("Läuft.", "Runs."))


def test_an_out_of_date_translation_of_a_built_in_role_shows_the_main_text(written, monkeypatch):
    monkeypatch.setattr("core.people.names._BUILT_IN", {"Rescue judge": "Name of the app"})
    role = RoleFactory.build(tournament=written, name="Rescue judge")
    with translation.override("de"):
        assert shown_role(role) == "Name of the app"
        role.translations = _de(name=("Jury", "Rescue judge"))
        assert shown_role(role) == "Jury"
        role.translations = _de(name=("Jury", "Judge"))
        assert shown_role(role) == "Rescue judge"


def test_someone_elses_translation_is_not_overwritten(host_client, written, role):
    url = _url("role_edit", written, pk=role.pk)
    data = _posted(host_client.get(url).context["form"], tr_de_name="Läufer")
    role.translations = _de(name=("Bote", "Runner"))
    role.save()

    response = host_client.post(url, data)

    assert response.status_code == 409
    role.refresh_from_db()
    assert role.translations["de"]["name"]["text"] == "Bote"

    # Nor lost when German left the settings after the page was opened.
    data = _posted(host_client.get(url).context["form"], tr_de_name="Kurier")
    written.other_languages = []
    written.save()
    refused = host_client.post(url, data)
    assert refused.status_code == 409 and "Kurier" in refused.content.decode()


def test_the_languages_of_a_tournament(host_client, written, role):
    role.translations = _de(name=("Läufer", "Runner"))
    role.save()
    url = _url("edit", written)

    def save(**changes):
        response = host_client.post(url, _posted(host_client.get(url).context["form"], **changes))
        assert response.status_code == 302, response.context["form"].errors
        written.refresh_from_db()

    save(name="Renamed")
    assert (written.main_language, written.other_languages) == ("en", ["de"])
    save(other_languages=[])
    assert written.other_languages == []
    form = host_client.get(_url("role_edit", written, pk=role.pk)).context["form"]
    assert "tr_de_name" not in form.fields
    with translation.override("de"):
        assert content.shown(role, "name", written) == "Runner"
    # The main language is never also one of the others.
    save(main_language="de", other_languages=["de", "en"])
    assert (written.main_language, written.other_languages) == ("de", ["en"])


def test_a_site_with_one_language_does_not_mention_languages(settings):
    settings.LANGUAGES = [("en", "English")]
    form = TournamentCreateForm(user=UserFactory(is_superuser=True))
    assert "main_language" not in form.fields and "other_languages" not in form.fields
    assert "languages" not in form.fields["copy_from"].help_text


def test_levels_keep_their_translations_through_renames_and_removals(host_client, written):
    licence = Qualification.objects.create(
        tournament=written, name="Licence", kind=Qualification.Kind.LEVELS, levels=["One", "Two"]
    )
    url = _url("qualification_edit", written, pk=licence.pk)

    def save(rows, **changes):
        form = host_client.get(url).context["form"]
        response = host_client.post(url, {**_posted(form, **changes), **level_rows(*rows)})
        assert response.status_code == 302, response.context["form"].errors
        licence.refresh_from_db()
        return licence.translations["de"]

    german = save(
        [("One", "One", 1), ("Two", "Two", 2)],
        tr_de_name="Lizenz",
        tr_de_level0="Eins",
        tr_de_level1="Zwei",
    )
    assert german["level:One"] == {"text": "Eins", "source": "One"}

    # Swapped names: each translation follows its level, and is out of date.
    german = save([("One", "Two", 1), ("Two", "One", 2)])
    assert german["level:Two"] == {"text": "Eins", "source": "One"}
    assert german["level:One"] == {"text": "Zwei", "source": "Two"}
    assert not content.is_current(licence, "de", "level:One")

    old_page = _posted(host_client.get(url).context["form"], tr_de_level0="Eins neu")
    german = save([("Two", "Two", 1), ("-One", "One", 2)])
    assert set(german) == {"name", "level:Two"}
    # The numbered fields of a page opened before the levels changed are refused.
    stale = host_client.post(url, {**old_page, **level_rows(("Two", "Two", 1))})
    assert stale.context["form"].stale


def test_a_join_link_and_a_sleeping_block_can_be_translated(host_client, client, written):
    form = host_client.get(_url("join_link_new", written)).context["link_form"]
    data = _posted(form, action="create", label="Helpers", tr_de_label="Helfende")
    response = host_client.post(_url("join_link_create", written), data)
    assert response.status_code == 302
    link = JoinLink.objects.get(label="Helpers")
    assert link.translations == _de(label=("Helfende", "Helpers"))

    # A translation that does not fit is refused with everything else.
    data = _posted(form, action="create", label="Crew", tr_de_label="x" * 101)
    host_client.post(_url("join_link_create", written), data)
    assert not JoinLink.objects.filter(label="Crew").exists()

    # So is one for a language that left the settings after the page was opened.
    written.other_languages = []
    written.save()
    data = _posted(form, action="create", label="Crew", tr_de_label="Trupp")
    refused = host_client.post(_url("join_link_create", written), data)
    page = refused.content.decode()
    assert refused.status_code == 409 and "Trupp" in page
    assert '<span lang="de">Deutsch (Du)</span></legend>' in page  # each draft names its language
    assert not JoinLink.objects.filter(label="Crew").exists()
    written.other_languages = ["de"]
    written.save()

    block = AccommodationBlock.objects.create(
        tournament=written, name="Gym", beds=10, is_default=True
    )
    url = _url("accommodation_blocks", written)
    page = host_client.get(url)
    data = _posted(page.context["settings_form"]) | _posted(page.context["formset"].management_form)
    for block_form in page.context["formset"].forms:
        data |= _posted(block_form)
    first = page.context["formset"].forms[0].prefix
    response = host_client.post(url, {**data, f"{first}-tr_de_name": "Turnhalle"})
    assert response.status_code == 302
    block.refresh_from_db()
    assert block.translations == _de(name=("Turnhalle", "Gym"))
    assert written.accommodation_blocks.count() == 1  # the empty row is still no block


@pytest.mark.parametrize("language", ["de", "de-formal"])
def test_a_volunteer_reads_german_and_the_stored_answers_do_not_change(
    client, written, role, language
):
    role.translations = _de(name=("Läufer", "Runner"), description=("Läuft.", "old text"))
    role.save()
    licence = Qualification.objects.create(
        tournament=written,
        name="Licence",
        kind=Qualification.Kind.LEVELS,
        levels=["One", "Two"],
        translations=_de(**{"name": ("Lizenz", "Licence"), "level:Two": ("Zwei", "Two")}),
    )
    client.force_login(UserFactory(first_name="Grace", last_name="Hopper", language=language))

    page = client.get(volunteer_url(written)).content.decode()

    assert "Läufer" in page and "Lizenz" in page and "Zwei" in page
    assert "Läuft." not in page and "Runs." in page  # out of date: the main text

    response = client.post(
        volunteer_url(written), sent(role, **{f"qualification_{licence.pk}": "Two"})
    )
    assert response.status_code == 302, response.context["form"].errors
    assert client.get(volunteer_url(written), follow=True).content.decode().count("Läufer")
    assert written.people.get().qualification_values.get(qualification=licence).value == "Two"


def test_a_corrected_translation_asks_only_its_own_readers_again(host_client, written):
    url = _url("applications_settings", written)
    form = host_client.get(url).context["notice_form"]
    data = _posted(form, body="Our words.", tr_de_body="Unsere Worte.")
    host_client.post(_url("applications_notice", written), data)
    notice = own_notice(written)
    assert notice.translations == _de(body=("Unsere Worte.", "Our words."))

    english, german = (make_applicant(tournament=written) for _ in range(2))
    record_answers(english, notice=current_notice(written))
    with translation.override("de"):
        record_answers(german, notice=current_notice(written))
    assert (english.privacy_notice_language, german.privacy_notice_language) == ("", "de")

    form = host_client.get(url).context["notice_form"]
    host_client.post(
        _url("applications_notice", written), _posted(form, tr_de_body="Bessere Worte.")
    )

    now = current_notice(written)
    assert now.pk != notice.pk
    assert confirmed_current(english, now)
    assert not confirmed_current(german, now)
    assert consent_record(german)["notice_text"] == "Unsere Worte."

    # The page from before that save is refused.
    stale = host_client.post(_url("applications_notice", written), _posted(form, body="Mine."))
    assert stale.status_code == 409
    assert own_notice(written).pk == now.pk

    # Once per text: also when German is dropped and its readers get the main text.
    host = UserFactory()
    assert mail_notice_change(written, host) == 1
    assert notice_mail_recipients(written) == []
    written.other_languages = []
    assert notice_mail_recipients(written) == [german]
    written.other_languages = ["de"]

    # Without German its readers get the main text, which they have not confirmed.
    with translation.override("de"):
        record_answers(german, notice=now)
    assert confirmed_current(german, now)
    written.other_languages = []
    assert not confirmed_current(german, now)
    written.other_languages = ["de"]

    # A saved page without a change is not a new text.
    rows = PrivacyNotice.objects.count()
    form = host_client.get(url).context["notice_form"]
    host_client.post(_url("applications_notice", written), _posted(form))
    assert PrivacyNotice.objects.count() == rows


def test_a_translation_of_the_built_in_notice_is_shown_as_it_is_recorded(written):
    german = _de(body=("Unsere Worte.", BUILT_IN_NOTICE))
    notice = save_notice(written, BUILT_IN_NOTICE, by=None, translations=german)
    person = make_applicant(tournament=written)
    with translation.override("de"):
        assert shown_text(notice) == "Unsere Worte."
        record_answers(person, notice=notice)
    assert consent_record(person)["notice_text"] == "Unsere Worte."


def test_a_translation_of_the_notice_that_is_too_long_is_named(host_client, written):
    form = host_client.get(_url("applications_settings", written)).context["notice_form"]
    data = _posted(form, body="Our words.", tr_de_body="x" * 10001)
    response = host_client.post(_url("applications_notice", written), data, follow=True)
    (message,) = response.context["messages"]
    assert "Deutsch" in str(message) and NOTICE_TOO_LONG not in str(message)


def test_a_copy_and_the_activity_log_have_the_translations(host_client, written, role):
    url = _url("role_edit", written, pk=role.pk)
    host_client.post(url, _posted(host_client.get(url).context["form"], tr_de_name="Läufer"))
    log = host_client.get(_url("activity", written)).content.decode()
    assert "Läufer" in log

    save_notice(written, "Our words.", by=None, translations=_de(body=("Unsere", "Our words.")))
    AccommodationBlock.objects.create(
        tournament=written, name="Gym", is_default=True, translations=_de(name=("Halle", "Gym"))
    )
    judge = written.roles.get(name="Rescue judge")
    judge.name, judge.translations = (
        "Jury",
        _de(name=("Preisgericht", "Jury"), description=("Urteilt", "")),
    )
    judge.save()
    target = TournamentFactory(main_language="de")
    copy_setup(written, target)
    target.refresh_from_db()
    assert (target.main_language, target.other_languages) == ("en", ["de"])
    assert target.roles.get(name="Runner").translations["de"]["name"]["text"] == "Läufer"
    # The built-in role keeps the target's name, so only the other translation comes along.
    assert list(target.roles.get(name="Rescue judge").translations["de"]) == ["description"]
    assert own_notice(target).translations["de"]["body"]["text"] == "Unsere"
    assert target.accommodation_blocks.get(name="Gym").translations["de"]["name"]["text"] == "Halle"
