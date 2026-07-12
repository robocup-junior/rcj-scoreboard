"""Guided-navigation helpers for the auto-place 'no dead-end' round-trip.

The auto-place confirm page links the host to the venue / referee pages
to fix a failing precondition. Those pages carry a ``next`` query param
back to the confirm page so the host is never stranded on a list page
after adding the missing data.

``next`` is attacker-controllable (it rides in the URL / form), so it
MUST be validated before any redirect uses it — otherwise it is a
textbook open-redirect. :func:`safe_next_url` is that single gate; views
and templates only ever consume its validated output.
"""

from urllib.parse import quote

from django.utils.http import url_has_allowed_host_and_scheme


def safe_next_url(request) -> str | None:
    """Return a validated ``next`` target, or ``None``.

    This deliberately mirrors Django's ``RedirectURLMixin.get_redirect_url``
    (same POST-then-GET read + ``url_has_allowed_host_and_scheme`` gate) but
    is a free function, not a CBV mixin: the auto-place ``_build_plan`` call
    site needs validation outside any view, and several consumers here are
    plain ``View`` subclasses (not ``FormView``) where ``RedirectURLMixin``
    would not slot in cleanly. Keep the validation logic identical to the
    framework's so it inherits the same security guarantees.

    Reads ``next`` from POST first (so it survives a form submit), then
    GET. Returns the value ONLY when it points at the current host with
    an allowed scheme; any off-site or protocol-relative URL is rejected
    to prevent an open redirect.
    """
    candidate = request.POST.get("next") or request.GET.get("next")
    if not candidate:
        return None
    if url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return None


def append_next(url: str, next_url: str | None) -> str:
    """Return ``url`` with ``?next=<next_url>`` appended (percent-encoded).

    This is the single implementation of the "carry ``next`` forward" rule;
    the ``url_with_next`` template tag delegates here. Encodes with
    :func:`urllib.parse.quote` keeping ``/`` literal — the same encoding as
    Django's ``urlencode`` template filter, so links built in Python and
    links rendered in templates are byte-identical.

    No-op when ``next_url`` is falsy, so callers can pass an unvalidated /
    absent value straight through without branching.
    """
    if not next_url:
        return url
    return f"{url}?next={quote(next_url, safe='/')}"


class NextUrlMixin:
    """Expose a validated ``next_url`` in the template context and offer a
    helper to carry it onto a reverse() target.

    Combine to the RIGHT of the view's auth/scoping mixins so
    ``self.request`` is set by the time ``get_context_data`` runs.
    """

    def get_next_url(self) -> str | None:
        return safe_next_url(self.request)

    def with_next(self, url: str) -> str:
        return append_next(url, self.get_next_url())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["next_url"] = self.get_next_url()
        return ctx
