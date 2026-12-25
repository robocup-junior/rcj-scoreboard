"""How the URL modules name a class-based view."""

from django.urls import path


def route(pattern, view, name, **initkwargs):
    """The URL pattern ``name`` for a view class; ``initkwargs`` go to its ``as_view``."""
    return path(pattern, view.as_view(**initkwargs), name=name)
