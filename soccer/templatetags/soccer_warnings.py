"""Template access to the warning registry, for ``soccer/_warning_confirm.html``."""

from django import template

from soccer.schedule import warnings as registry

register = template.Library()


@register.simple_tag
def warning_heading(level):
    return registry.HEADINGS.get(level, registry.HEADINGS[registry.AMBER])


@register.simple_tag
def warning_button_suffix(level, kinds=()):
    return registry.button_suffix(level, kinds or ())


@register.simple_tag
def warning_logged_note():
    return registry.LOGGED_NOTE


@register.simple_tag
def warning_legend():
    return registry.legend()


@register.simple_tag
def warning_sentence(key):
    return registry.sentence(key)


@register.simple_tag
def warning_name(key):
    return registry.name(key)
