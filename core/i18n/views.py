from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect
from django.utils import translation
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_POST
from django.views.i18n import JavaScriptCatalog

from core.i18n import choice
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
    browser keeps it until it changes."""

    packages = ("core",)

    def get(self, request, language, version):
        if not choice.supported(language):
            raise Http404
        with translation.override(language):
            response = super().get(request, domain="djangojs")
        patch_cache_control(response, public=True, max_age=365 * 24 * 3600, immutable=True)
        return response
