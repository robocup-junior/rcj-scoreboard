from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect
from django.utils import translation
from django.utils.cache import add_never_cache_headers, patch_cache_control
from django.views.decorators.http import require_POST
from django.views.i18n import JavaScriptCatalog

from core.i18n import catalogs, choice
from core.web.nav import safe_next_url


@require_POST
def set_language(request):
    code = choice.supported(request.POST.get("language"))
    if not code:
        return HttpResponseBadRequest("Unknown language.")
    if request.user.is_authenticated and request.user.language != code:
        request.user.language = code
        request.user.save(update_fields=["language"])
    response = HttpResponseRedirect(safe_next_url(request) or "/")
    choice.set_cookie(response, request, code)
    return response


class ScriptCatalog(JavaScriptCatalog):
    """The texts scripts show, in one language. The address carries the catalog's version, so a
    browser keeps it until it changes. During a deploy the old release may be asked for the new
    version: its texts are not kept under that address."""

    packages = ("core",)

    def get(self, request, language, version):
        if not choice.supported(language):
            raise Http404
        with translation.override(language):
            response = super().get(request, domain="djangojs")
        if version == catalogs.script_version(language):
            # Not for shared caches: the response may carry the visitor's session cookie.
            patch_cache_control(response, private=True, max_age=365 * 24 * 3600, immutable=True)
        else:
            add_never_cache_headers(response)
        return response
