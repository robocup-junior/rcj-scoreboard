"""The mail of the volunteer flow in the reader's language (Shape 63)."""

import pytest
from django.urls import reverse

from core.mail.language import text_for
from core.mail.models import MailTemplate
from core.mail.volunteer_texts import (
    Purpose,
    ensure_volunteer_texts,
    grant_mails,
    volunteer_mail,
)
from core.people.models import Role
from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory, UserFactory, make_applicant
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


def test_a_language_the_tournament_does_not_offer_and_no_account_get_the_main_one(written, greta):
    nobody = make_applicant(tournament=written, user=None)
    assert "excited to have you" in _accepted(written, nobody).html_body
    written.other_languages = []
    assert "excited to have you" in _accepted(written, greta).html_body


def test_a_changed_text_reads_in_the_main_language_until_all_of_it_is_translated(written, greta):
    text = ensure_volunteer_texts(written)[Purpose.ACCEPTED]
    _edit(text, subject="Welcome aboard")
    assert _accepted(written, greta).subject == "Welcome aboard"
    # A mail never mixes two languages.
    assert "excited to have you" in _accepted(written, greta).html_body

    _edit(text, translations=_german(text, subject="Willkommen an Bord"))
    mail = _accepted(written, greta)
    assert mail.subject == "Willkommen an Bord"

    _edit(text, subject="Welcome")
    assert _accepted(written, greta).subject == "Welcome"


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


def test_a_copied_tournament_keeps_the_translations(written):
    text = ensure_volunteer_texts(written)[Purpose.ACCEPTED]
    _edit(text, translations=_german(text, subject="Willkommen"))
    target = TournamentFactory()
    copy_setup(written, target)
    copied = MailTemplate.objects.get(tournament=target, purpose=Purpose.ACCEPTED)
    assert copied.translations["de"]["subject"]["text"] == "Willkommen"
