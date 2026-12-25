"""The validated ``next`` round-trip that brings a host back to the page that sent them."""

from urllib.parse import urlencode

from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme


def jump_target(*, matches: bool, runs: bool) -> str:
    """What the Jump to box finds for someone who may open ``matches``, ``runs`` or both."""
    if matches and runs:
        return "match or run"
    return "run" if runs else "match"


def safe_next_url(request) -> str | None:
    """``next`` from POST then GET, only if it stays on this host (open-redirect gate) and is a
    path or a full URL: ``redirect`` looks any other word up as a view name.

    Same check as Django's ``RedirectURLMixin``, as a function so non-``FormView``
    views and the auto-place planner can share it.
    """
    candidate = request.POST.get("next") or request.GET.get("next")
    if (
        candidate
        and candidate.startswith(("/", "http://", "https://"))
        and url_has_allowed_host_and_scheme(
            candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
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


def league_url(league, name: str, **extra) -> str:
    """``reverse(name)`` of a page of ``league``, without a view at hand."""
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, **extra}
    return reverse(name, kwargs=kwargs)


def stage_url(stage, name: str, **extra) -> str:
    """``reverse(name)`` of a page of ``stage``, without a view at hand."""
    return league_url(stage.league, name, pk=stage.pk, **extra)
