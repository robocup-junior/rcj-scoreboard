"""The decide forms of a volunteer application (``templates/people/_approval_actions.html``)."""

from django import template

from core.people.approval import seen_state

register = template.Library()


@register.filter
def seen(person, tournament) -> str:
    """The ``seen`` token a decide form on ``person`` posts: the application the page shows,
    its state and what was sent (``core.people.approval.seen_state``), which the decide view
    checks still holds."""
    return seen_state(person, tournament.approval_mode)
