"""The validated ``next`` round-trip that brings a host back to the page that sent them."""

from urllib.parse import urlencode

from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _

#: The words of the Jump to box and its answers, by ``jump_target``.
JUMP_WORDS = {
    "match": {
        "title": _("Jump to match"),
        "placeholder": _("match #"),
        "label": _("Match number"),
        "empty": _("Enter a match number."),
        "missing": _("There is no match %(number)s in this tournament."),
    },
    "run": {
        "title": _("Jump to run"),
        "placeholder": _("run #"),
        "label": _("Run number or code"),
        "empty": _("Enter a run number."),
        "missing": _("There is no run %(number)s in this tournament."),
    },
    "match or run": {  # not translated: a key
        "title": _("Jump to match or run"),
        "placeholder": _("match or run #"),
        "label": _("Match or run number or code"),
        "empty": _("Enter a match or run number."),
        "missing": _("There is no match or run %(number)s in this tournament."),
    },
}


def jump_target(*, matches: bool, runs: bool) -> str:
    """What the Jump to box finds for someone who may open ``matches``, ``runs`` or both: a key of
    ``JUMP_WORDS``."""
    if matches and runs:
        return "match or run"  # not translated
    return "run" if runs else "match"


def safe_next_url(request, *, post_only: bool = False) -> str | None:
    """``next`` from POST (then GET unless ``post_only``), only if it stays on this host."""
    candidate = (
        request.POST.get("next")
        if post_only
        else (request.POST.get("next") or request.GET.get("next"))
    )
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return None


def append_next(url: str, next_url: str | None) -> str:
    if not next_url:
        return url
    return f"{url}{'&' if '?' in url else '?'}{urlencode({'next': next_url})}"


class NextUrlMixin:
    """Puts the validated ``next_url`` in the context."""

    def get_next_url(self) -> str | None:
        return safe_next_url(self.request)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["next_url"] = self.get_next_url()
        return ctx
