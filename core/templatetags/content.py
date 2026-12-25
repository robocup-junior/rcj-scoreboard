"""``{{ link|shown:"label" }}``: an organizers' text in the reader's language."""

from django import template

from core.i18n import content

register = template.Library()


@register.filter
def shown(obj, field: str) -> str:
    return content.shown(obj, field)
