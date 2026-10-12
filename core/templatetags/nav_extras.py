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
def url_with_return(context, viewname, **kwargs):
    """``reverse()`` plus ``?next=`` pointing back at *this* page, query string included.

    ``url_with_next`` forwards where the host came from; this sends them back to the
    page holding the link, so saving an edit returns to the filtered list they were on.
    """
    url = reverse(viewname, kwargs=kwargs)
    request = context.get("request")
    here = request.get_full_path() if request is not None else ""
    return f"{url}?next={urlencode(here)}" if here else url
