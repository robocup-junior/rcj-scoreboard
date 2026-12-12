"""``{% screen_chooser leagues "id" %}``: the venue screen chooser (``calendar/_screen_chooser.html``)."""

from django import template

from core.views.venue_screen import MODES

register = template.Library()


@register.inclusion_tag("calendar/_screen_chooser.html", takes_context=True)
def screen_chooser(context, leagues, chooser_id):
    """The chooser over ``leagues`` of the page's tournament; ``chooser_id`` keeps two choosers
    on a page apart."""
    return {
        "tournament": context["tournament"],
        "leagues": leagues,
        "modes": MODES,
        "default_mode": MODES[0][0],
        "chooser_id": chooser_id,
    }
