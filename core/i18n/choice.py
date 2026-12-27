"""Which language a visitor reads: the one saved on their account, else the one this browser
chose before, else English. Team pages open in the browser's language when nothing was chosen; the
sign-up pages only offer it, so nobody fills in a form in a language they did not pick."""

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
    user = request.user
    saved = supported(user.language) if user.is_authenticated else ""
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


def offered(request) -> str:
    """The browser's language, when the page is not in it and the visitor has not chosen yet."""
    if chosen(request) or _follows_browser(request):
        return ""
    found = _preferred(request)
    return "" if found == ENGLISH else found


def _follows_browser(request) -> bool:
    return request.resolver_match.view_name in pages.FOLLOW_BROWSER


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
            request.translated_page = True
            language = chosen(request)
            if not language and _follows_browser(request):
                language = _preferred(request)
            translation.activate(language or ENGLISH)


def languages(request):
    """Context processor: the language menu and the offer, on translated pages only."""
    if not getattr(request, "translated_page", False):
        return {}
    current = translation.get_language()
    return {
        "language_menu": options(),
        "language_offer": offered(request),
        "language_script": "" if current == ENGLISH else catalogs.script_version(current),
    }
