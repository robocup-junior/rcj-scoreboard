"""The mail of the volunteer flow in the reader's language (Shape 63)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import translation

from core.mail.language import text_for
from core.mail.models import MailTemplate
from core.mail.volunteer_texts import (
    Purpose,
    ensure_volunteer_texts,
    grant_mails,
    rejection_text,
    volunteer_mail,
)
from core.people.accommodation import confirmed_mail
from core.people.accommodation_models import AccommodationRequest
from core.people.approvers import waiting_summary
from core.people.models import Role
from core.setup.copy_tournament import copy_setup
from core.tests.factories import RoleFactory, TournamentFactory, UserFactory, make_applicant
from tests.helpers import unchanged_post

pytestmark = pytest.mark.django_db


@pytest.fixture
def written(public_tournament):
    """A tournament written in English and German."""
    public_tournament.other_languages = ["de"]
    public_tournament.save(update_fields=["other_languages"])
    return public_tournament


@pytest.fixture
def greta(written):
    return make_applicant(tournament=written, user=UserFactory(language="de"), first_name="Greta")


def _judge(tournament):
    """The built-in role, which a new tournament already has."""
    return Role.objects.get(tournament=tournament, name="Rescue judge")


def _accepted(tournament, reader):
    return volunteer_mail(tournament, Purpose.ACCEPTED, reader=reader, applicant=reader)


def _edit(template, **changes):
    for name, value in changes.items():
        setattr(template, name, value)
    template.save()


def _german(template, **texts):
    return {
        "de": {name: {"text": t, "source": getattr(template, name)} for name, t in texts.items()}
    }


def test_the_reader_decides_the_language_not_whoever_causes_the_mail(written, greta):
    paul = make_applicant(tournament=written, user=UserFactory(language="en"))
    with translation.override("de"):
        english = _accepted(written, paul)
    german = _accepted(written, greta)
    assert "was approved" in english.html_body
    assert german.subject.startswith("Du bist Volunteer bei")
    assert "Hallo Greta," in german.html_body


@pytest.mark.parametrize(
    ("offered", "reads", "subject"),
    [
        (["de"], "de-formal", "Du bist Volunteer bei"),
        (["de-formal"], "de", "Sie sind Volunteer bei"),
        (["de", "de-formal"], "de-formal", "Sie sind Volunteer bei"),
        (["de", "de-formal"], "de", "Du bist Volunteer bei"),
    ],
)
def test_the_other_form_of_the_readers_language_comes_before_the_main_one(
    written, offered, reads, subject
):
    written.other_languages = offered
    written.save(update_fields=["other_languages"])
    reader = make_applicant(tournament=written, user=UserFactory(language=reads))
    assert _accepted(written, reader).subject.startswith(subject)


def test_a_language_the_tournament_does_not_offer_and_no_account_get_the_main_one(written, greta):
    nobody = make_applicant(tournament=written, user=None)
    assert "was approved" in _accepted(written, nobody).html_body
    written.other_languages = []
    assert "was approved" in _accepted(written, greta).html_body
    written.main_language = "de"
    ensured = _accepted(written, nobody)
    # The saved text is still the standard one, written before the main language changed.
    assert "wurde angenommen" in ensured.html_body


def test_a_changed_text_reads_in_the_main_language_until_all_of_it_is_translated(written, greta):
    text = ensure_volunteer_texts(written)[Purpose.ACCEPTED]
    _edit(text, subject="Welcome aboard")
    assert _accepted(written, greta).subject == "Welcome aboard"
    # A mail never mixes two languages.
    assert "was approved" in _accepted(written, greta).html_body

    _edit(text, translations=_german(text, subject="Willkommen an Bord"))
    mail = _accepted(written, greta)
    assert mail.subject == "Willkommen an Bord"
    assert "wurde angenommen" in mail.html_body  # the body is still the standard one

    _edit(text, subject="Welcome")
    assert _accepted(written, greta).subject == "Welcome"


def test_role_names_are_in_the_language_of_the_mail(written, greta):
    built_in = _judge(written)
    own = RoleFactory(tournament=written, name="Runner")
    _edit(own, translations=_german(own, name="Läufer*in"))
    (mail,) = grant_mails(greta, written, [built_in, own])
    assert "Rescue: Jury und Läufer*in" in mail.html_body
    assert "Rescue judge" not in mail.html_body
    (seat,) = grant_mails(greta, written, [])
    assert "Organisationsteam" in seat.html_body


def test_a_half_edited_text_stays_in_one_language_when_the_main_one_changes(written):
    text = ensure_volunteer_texts(written)[Purpose.ACCEPTED]
    _edit(text, html_body="<p>Come at nine</p>")
    written.main_language, written.other_languages = "de", ["en"]
    written.save(update_fields=["main_language", "other_languages"])
    language, subject, html = text_for(text, written, "de")
    assert (language, subject, html) == ("de", text.subject, "<p>Come at nine</p>")


def test_a_roles_own_text_that_is_not_translated_has_english_fills_too(written, greta):
    role = _judge(written)
    text = MailTemplate.objects.create(
        tournament=written, name="Role", subject="Hi", html_body="<p>You are ${role_names}</p>"
    )
    _edit(role, acceptance_template=text)
    (mail,) = grant_mails(greta, written, [role])
    assert mail.html_body == "<p>You are Rescue judge</p>"
    _edit(
        text, translations=_german(text, subject="Hallo", html_body="<p>Du bist ${role_names}</p>")
    )
    (mail,) = grant_mails(greta, written, [role])
    assert mail.subject == "Hallo"
    assert "Rescue judge" not in mail.html_body


def test_nights_are_named_in_the_language_of_the_mail(written, greta):
    request = AccommodationRequest(
        person=greta, confirmed_nights=["2027-05-05", "2027-05-06"], state="confirmed"
    )
    assert "2 Nächte: Mi" in confirmed_mail(request).html_body


def test_the_digest_counts_in_german():
    with translation.override("de"):
        assert waiting_summary(1, datetime.timedelta(minutes=5)) == (
            "1 Bewerbung wartet auf Deine Entscheidung. Sie wartet seit weniger als einer Stunde."
        )
        assert waiting_summary(3, datetime.timedelta(days=4)).endswith("wartet seit 4 Tagen.")


def test_the_rejection_editor_opens_in_the_language_of_the_applicant(written, greta):
    language, _subject, html = rejection_text(greta)
    assert language == "de"
    assert "können wir Dich leider nicht" in html


def test_the_role_editor_names_the_page_for_translations_only_with_a_second_language(
    client, written
):
    client.force_login(UserFactory(is_superuser=True))
    url = reverse("tournament:role_edit", kwargs={"slug": written.slug, "pk": _judge(written).pk})

    def help_text():
        return client.get(url).context["form"]["acceptance_body"].help_text

    assert "translat" in help_text()
    written.other_languages = []
    written.save(update_fields=["other_languages"])
    assert "translat" not in help_text()


def _form(client, written):
    client.force_login(UserFactory(is_superuser=True))
    text = ensure_volunteer_texts(written)[Purpose.ACCEPTED]
    url = reverse("tournament:mail_template_edit", kwargs={"slug": written.slug, "pk": text.pk})
    return text, url, unchanged_post(client.get(url).context["form"])


def test_the_editor_shows_the_standard_translation_and_does_not_keep_it_unchanged(client, written):
    text, url, data = _form(client, written)
    form = client.get(url).context["form"]
    assert "wurde angenommen" in data["tr_de_html_body"]
    assert not form.translation_languages[0]["missing"]
    assert client.post(url, data).status_code == 302
    text.refresh_from_db()
    assert text.translations == {}


def test_a_translation_written_in_the_editor_is_cleaned_and_sent(client, written, greta):
    text, url, data = _form(client, written)
    data["tr_de_html_body"] = "<p>Schön, dass Du kommst<script>x()</script></p>"
    assert client.post(url, data).status_code == 302
    text.refresh_from_db()
    assert "script" not in text.translations["de"]["html_body"]["text"]
    assert "Schön, dass Du kommst" in _accepted(written, greta).html_body

    data["html_body"] = "<p>New</p>"
    form = client.get(url).context["form"]
    data = {**data, "tr_de_html_body": form["tr_de_html_body"].value(), "token": data["token"]}
    data.update({f.html_name: f.value() for f in form.hidden_fields()})
    assert client.post(url, data).status_code == 302
    assert _accepted(written, greta).html_body == "<p>New</p>"


def test_the_editor_shows_a_standard_text_in_a_main_language_changed_since(client, written):
    ensure_volunteer_texts(written)
    written.main_language, written.other_languages = "de", ["en"]
    written.save(update_fields=["main_language", "other_languages"])
    _text, _url, data = _form(client, written)
    assert "wurde angenommen" in data["html_body"]
    assert "was approved" in data["tr_en_html_body"]


def test_a_copied_tournament_keeps_the_translations(written):
    text = ensure_volunteer_texts(written)[Purpose.ACCEPTED]
    _edit(text, translations=_german(text, subject="Willkommen"))
    target = TournamentFactory()
    copy_setup(written, target)
    copied = MailTemplate.objects.get(tournament=target, purpose=Purpose.ACCEPTED)
    assert copied.translations["de"]["subject"]["text"] == "Willkommen"
