"""Which language a mail to a volunteer is written in, and its text in that language.

The reader's own language counts, never the one of whoever causes the mail. A reader without an
account, or whose language the tournament does not offer, reads its main language.
"""

from django.conf import settings
from django.db.models.functions import Lower
from django.utils import translation
from django.utils.translation import gettext

from core.i18n import content
from core.mail.models import MailTemplate
from core.mail.texts import VOLUNTEER_DEFAULTS
from core.models import User
from core.richtext import sanitize_host_html

FIELDS = ("subject", "html_body")


def reader_language(tournament, who) -> str:
    """``who``: a volunteer (``Person``) or an account."""
    account = getattr(who, "user", None) or who
    language = getattr(account, "language", "")
    main = content.main_language(tournament)
    return language if language in content.other_languages(tournament) else main


def languages_by_address(tournament, emails) -> dict[str, str]:
    """``{lower-cased address: language}`` of the accounts among ``emails`` that read another
    language of the tournament than its main one, which everyone else gets."""
    others = content.other_languages(tournament)
    if not others:
        return {}
    accounts = User.objects.annotate(address=Lower("email")).filter(
        address__in={email.strip().lower() for email in emails}, language__in=others
    )
    return dict(accounts.values_list("address", "language"))


def language_of_address(tournament, email: str) -> str:
    found = languages_by_address(tournament, [email])
    return found.get(email.strip().lower()) or content.main_language(tournament)


def standard(purpose, language: str) -> dict[str, str]:
    """The subject and the HTML the app itself writes for ``purpose``."""
    _name, subject, html = VOLUNTEER_DEFAULTS[purpose]
    with translation.override(language):
        return {"subject": gettext(subject), "html_body": gettext(html)}


def standard_text(template: MailTemplate, field: str, language: str) -> str:
    """The app's own text for ``field`` in ``language``, or "" once an organizer changed the
    text: a translation of the old one would then say something else."""
    if template.purpose not in VOLUNTEER_DEFAULTS:
        return ""
    # Cleaned, as saving a text on the page does.
    written = sanitize_host_html(getattr(template, field)) if field == "html_body" else ""
    for code, _name in settings.LANGUAGES:
        text = standard(template.purpose, code)[field]
        same = sanitize_host_html(text) == written if written else text == getattr(template, field)
        if same:
            return standard(template.purpose, language)[field]
    return ""


def text_for(template: MailTemplate, tournament, language: str) -> tuple[str, str, str]:
    """``(language, subject, html)`` of the mail to a reader of ``language``: all in their
    language, else all in the main one, so no mail mixes two."""
    texts = [_text(template, field, language) for field in FIELDS]
    main = content.main_language(tournament)
    if language != main and all(texts):
        return language, *texts
    return main, *(
        standard_text(template, field, main) or getattr(template, field) for field in FIELDS
    )


def _text(template, field, language) -> str:
    if content.is_current(template, language, field):
        return content.entry(template, language, field)["text"]
    return standard_text(template, field, language)
