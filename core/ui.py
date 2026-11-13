"""Helpers for the page layout components (``core/templatetags/ui.py``, docs/DESIGN.md)."""

from urllib.parse import urlencode

from django.urls import reverse


def tab_list(active, entries):
    """Tab items from ``(key, label, url)`` entries; an entry without a url is left out."""
    return [
        {"key": key, "label": label, "url": url, "active": key == active}
        for key, label, url in entries
        if url
    ]


def tab_items(request, spec, active, *, keep=(), **url_kwargs):
    """The items of ``{% page_tabs %}`` from ``spec``, a list of ``(key, label, url_name)``.

    Every url is ``reverse(url_name, kwargs=url_kwargs)``; the GET parameters named in ``keep``
    (``("sport",)``) are carried over from ``request``. ``active`` is the key of the current tab.
    """
    query = urlencode([(name, request.GET[name]) for name in keep if request.GET.get(name)])
    suffix = f"?{query}" if query else ""
    return tab_list(
        active,
        [(key, label, reverse(name, kwargs=url_kwargs) + suffix) for key, label, name in spec],
    )
