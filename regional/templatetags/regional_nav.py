"""What the scoreboard's own pages show of the regions: "Getting started" on the home page and
"Your regions" in the side menu. The rules are in ``regional.founding``."""

from django import template

from regional import founding

register = template.Library()


@register.simple_tag
def getting_started(user):
    """The cards of "Getting started" for ``user``; empty when the block is not shown."""
    return founding.getting_started(user)


@register.simple_tag
def your_regions(user):
    """The regions of the side menu's "Your regions"; each is shown with its state pill
    (``regional/_founding_state.html``)."""
    return founding.your_regions(user)
