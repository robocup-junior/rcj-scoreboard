"""Which language a mail to a volunteer is written in, and its text in that language.

The reader's own language counts, never the one of whoever causes the mail. A reader without an
account, or whose language the tournament does not offer in any form, reads its main language.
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
    return content.readable(tournament, getattr(account, "language", ""))[0]


def languages_by_address(tournament, emails) -> dict[str, str]:
    """``{lower-cased address: language}`` of the accounts among ``emails`` that read another
    language of the tournament than its main one, which everyone else gets."""
    main = content.main_language(tournament)
    best = {code: content.readable(tournament, code)[0] for code, _name in settings.LANGUAGES}
    others = {code: language for code, language in best.items() if language != main}
    if not others:
        return {}
    accounts = User.objects.annotate(address=Lower("email")).filter(
        address__in={email.strip().lower() for email in emails}, language__in=others
    )
    return {address: others[code] for address, code in accounts.values_list("address", "language")}


def language_of_address(tournament, email: str) -> str:
    found = languages_by_address(tournament, [email])
    return found.get(email.strip().lower()) or content.main_language(tournament)


def standard(purpose, language: str) -> dict[str, str]:
    """The subject and the HTML the app itself writes for ``purpose``: both in ``language``, or
    both in English while one of them is not translated."""
    _name, subject, html = VOLUNTEER_DEFAULTS[purpose]
    with translation.override(language):
        texts = {"subject": gettext(subject), "html_body": gettext(html)}
    if texts["subject"] == subject or texts["html_body"] == html:
        return {"subject": subject, "html_body": html}
    return texts


def standard_text(template: MailTemplate, field: str, language: str) -> str:
    """The app's own text for ``field`` in ``language``, or "" once an organizer changed the
    text: a translation of the old one would then say something else."""
    if template.purpose not in VOLUNTEER_DEFAULTS:
        return ""
    # Cleaned, as saving a text on the page does.
    clean = sanitize_host_html if field == "html_body" else str
    written = clean(getattr(template, field))
    if any(
        clean(standard(template.purpose, code)[field]) == written for code, _ in settings.LANGUAGES
    ):
        return standard(template.purpose, language)[field]
    return ""


def main_texts(template: MailTemplate, main: str) -> list[str]:
    """The subject and HTML in the main language: the app's own while nobody changed either,
    else both as saved, so a text from before the main language changed stays in one language."""
    standard_texts = [standard_text(template, field, main) for field in FIELDS]
    if all(standard_texts):
        return standard_texts
    return [getattr(template, field) for field in FIELDS]


def text_for(template: MailTemplate, tournament, language: str) -> tuple[str, str, str]:
    """``(language, subject, html)`` of the mail to a reader of ``language``: all in their
    language, else all in the main one, so no mail mixes two."""
    *others, main = content.readable(tournament, language)
    for code in others:
        texts = [_text(template, field, code) for field in FIELDS]
        if all(texts):
            return code, *texts
    return main, *main_texts(template, main)


def _text(template, field, language) -> str:
    if content.is_current(template, language, field):
        return content.entry(template, language, field)["text"]
    return standard_text(template, field, language)
