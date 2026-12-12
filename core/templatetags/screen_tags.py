"""``{% screen_chooser leagues "id" %}``: the venue screen chooser (``calendar/_screen_chooser.html``)."""

from django import template

from core.calendar import screen_setting as s
from core.web.picklists import league_value_groups

register = template.Library()


def _pairs(values, unit=""):
    return [(str(v), f"{v}{unit}") for v in values]


@register.inclusion_tag("calendar/_screen_chooser.html", takes_context=True)
def screen_chooser(context, leagues, chooser_id):
    """The chooser over ``leagues`` of the page's tournament; ``chooser_id`` keeps two choosers
    on a page apart. The sub-leagues are grouped under their RCJ league, whose heading tick takes
    them all; "More options" holds the rest of ``core.calendar.screen_setting.Setting`` and the
    screen's shape, each defaulting to what the screen assumes without it."""
    default = s.Setting()
    return {
        "tournament": context["tournament"],
        "league_choices": league_value_groups(leagues),
        "modes": s.MODES,
        "default_mode": default.mode,
        "panels": s.PANELS,
        "default_panels": list(default.panels),
        "options": [
            ("every", "Seconds per page", _pairs(s.SECONDS, " s"), str(default.seconds)),
            ("next", "Up next per field", _pairs(s.PER_LOCATION), str(default.per_location)),
            (
                "results",
                "Results per field",
                _pairs(s.RESULTS_PER_LOCATION),
                str(default.results_per_location),
            ),
            (
                "top",
                "Standings rows per league",
                _pairs(s.STANDINGS_TOP),
                str(default.standings_top),
            ),
            ("size", "Screen size", s.SIZES, s.Shape().size),
            ("orient", "Screen", s.ORIENTATIONS, s.Shape().orientation),
        ],
        "chooser_id": chooser_id,
    }
