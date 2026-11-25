from django import template
from django.template.defaultfilters import urlencode
from django.urls import reverse

from core.fields.routes import FIELD_ROUTES

register = template.Library()


@register.simple_tag(takes_context=True)
def field_url(context, kind, next_too=False, **kwargs):
    """The URL of a Fields-page route on the page being rendered (league or tournament level).

    ``kind`` is a key of ``core.fields.routes.FIELD_ROUTES``; the scope kwargs (``slug``, and
    ``abbrev`` on a league's page) come from the context. ``next_too`` carries the page's
    validated ``next_url`` on, like ``url_with_next``.
    """
    all_fields = context.get("fields_all", False)
    scope = {"slug": context["tournament"].slug}
    if not all_fields:
        scope["abbrev"] = context["league"].abbrev
    url = reverse(FIELD_ROUTES[all_fields][kind], kwargs={**scope, **kwargs})
    next_url = context.get("next_url") if next_too else None
    return f"{url}?next={urlencode(next_url)}" if next_url else url
