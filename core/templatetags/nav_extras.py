from django import template
from django.template.defaultfilters import urlencode
from django.urls import reverse

register = template.Library()


@register.simple_tag(takes_context=True)
def url_with_next(context, viewname, **kwargs):
    """``reverse()`` plus ``?next=`` from the context's already-validated ``next_url``."""
    url = reverse(viewname, kwargs=kwargs)
    next_url = context.get("next_url")
    return f"{url}?next={urlencode(next_url)}" if next_url else url


@register.simple_tag(takes_context=True)
def url_back_here(context, viewname, **kwargs):
    """``reverse()`` plus ``?next=`` pointing at the current page, to start a round-trip.

    The target must still gate ``next`` through ``core.nav.safe_next_url``.
    """
    url = reverse(viewname, kwargs=kwargs)
    return f"{url}?next={urlencode(context['request'].get_full_path())}"
