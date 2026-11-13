"""Template helpers for the Documents pages."""

from django import template

register = template.Library()


@register.simple_tag(name="deadline_label")
def deadline_label_tag(deadline, config, tournament):
    """A deadline with its zone (``Fri 7 Nov 23:59 AoE``); the page script adds the viewer's
    own reading when their zone differs."""
    from documents.deadlines import deadline_html

    return deadline_html(deadline, getattr(config, "deadline_zone", ""), tournament)


@register.simple_tag(name="deadline_shortcuts")
def deadline_shortcuts_tag(tournament):
    """The deadline buttons (first day, two weeks before) of ``tournament``."""
    from documents.deadlines import deadline_shortcuts

    return deadline_shortcuts(tournament)
