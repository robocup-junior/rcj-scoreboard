"""Template helper for the team portal's document card (#402).

``League.rescue_document_config`` was a OneToOne reverse accessor; a league now has one
config per material kind, so templates ask for the Rescue ``document`` one explicitly."""

from django import template

from rescue.documents import document_config_for

register = template.Library()


@register.filter(name="document_config")
def document_config(league):
    """The league's Rescue ``document`` config, or None."""
    return document_config_for(league)
