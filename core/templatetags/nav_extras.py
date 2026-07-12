"""Template helpers for the guided ``next`` round-trip navigation.

``url_with_next`` reverses a view and appends ``?next=<next_url>`` when a
``next_url`` is present in the template context — the single place that
builds a "carry the round-trip forward" link. Before this existed, every
action link hand-wrote ``{% if next_url %}?next={{ next_url|urlencode }}{% endif %}``,
which was copy-pasted ~15 times and twice shipped with a link that forgot
the suffix (a dead-end). Routing every link through one tag removes that
class of bug. The companion ``templates/_next_field.html`` does the same
job for the hidden field that carries ``next`` through a form POST.
"""

from django import template
from django.urls import reverse

from core.nav import append_next

register = template.Library()


@register.simple_tag(takes_context=True)
def url_with_next(context, viewname, **kwargs):
    """Reverse ``viewname`` (with ``kwargs``) and append the context's
    validated ``next_url`` as ``?next=...`` when set.

    ``next_url`` is only ever the orchestrator-validated value (set by
    ``NextUrlMixin`` via ``safe_next_url``), so it is safe to reflect into
    the href. Delegates to :func:`core.nav.append_next`, whose encoding
    matches the ``urlencode`` template filter the inline fragments used,
    so rendered links are unchanged.
    """
    return append_next(reverse(viewname, kwargs=kwargs), context.get("next_url"))
