"""Which language a visitor reads: the one saved on their account, else the one this browser
chose before, else the browser's, else English."""

from django.conf import settings
from django.utils import translation
from django.utils.cache import patch_vary_headers
from django.utils.translation.trans_real import parse_accept_lang_header

from core.i18n import catalogs, pages
from core.i18n.catalogs import ENGLISH


def options() -> list:
    """``[(code, name)]`` to choose from; empty while there is only one language."""
    return settings.LANGUAGES if len(settings.LANGUAGES) > 1 else []


def supported(code) -> str:
    return code if code in dict(settings.LANGUAGES) else ""


def chosen(request) -> str:
    """The language this visitor picked, or "" when they never did."""
    # An error page can come before the middleware that says who is signed in.
    user = getattr(request, "user", None)
    saved = supported(user.language) if user and user.is_authenticated else ""
    return saved or supported(request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME))


def _preferred(request) -> str:
    """The first of the browser's languages that we have, or ""."""
    for code, wish in parse_accept_lang_header(request.headers.get("Accept-Language", "")):
        if not wish:  # "de;q=0" refuses the language
            continue
        try:
            found = translation.get_supported_language_variant(code)
        except LookupError:
            continue
        return found
    return ""


def activate(request):
    """Show the rest of this request in the visitor's language."""
    request.translated_page = True
    translation.activate(chosen(request) or _preferred(request) or ENGLISH)


def fix(request, code):
    """Show the rest of this request in ``code``, for a page whose address names its language (a
    TV in the hall). A language we do not have changes nothing."""
    if supported(code):
        request.translated_page = True
        translation.activate(code)


def keep_english(request):
    """For a view that shows organizers tools that are not translated yet: the whole page in
    English, not half of it."""
    request.translated_page = False
    translation.activate(ENGLISH)


def same_language(request) -> dict:
    """What a page adds to the address of its data, so both come in one language."""
    return {} if request.translated_page else {"english": "1"}


def set_cookie(response, request, code):
    response.set_cookie(
        settings.LANGUAGE_COOKIE_NAME,
        code,
        max_age=365 * 24 * 3600,
        secure=request.is_secure(),
        httponly=True,
        samesite="Lax",
    )


def keep_on_account(request, user):
    """At sign-in: the language chosen before it becomes the account's, unless it has one."""
    code = supported(request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME))
    if code and not user.language:
        user.language = code
        user.save(update_fields=["language"])


class LanguageMiddleware:
    """Switches the listed pages to the visitor's language; everything else stays English."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with translation.override(ENGLISH):
            response = self.get_response(request)
        if getattr(request, "translated_page", False):
            patch_vary_headers(response, ["Accept-Language", "Cookie"])
        return response

    def process_view(self, request, _view, _args, _kwargs):
        if request.resolver_match.view_name in pages.VIEWS:
            activate(request)


def languages(request):
    """Context processor: the language menu, on translated pages only."""
    if not getattr(request, "translated_page", False):
        return {}
    current = translation.get_language()
    return {
        "language_menu": options(),
        "language_script": "" if current == ENGLISH else catalogs.script_version(current),
    }
