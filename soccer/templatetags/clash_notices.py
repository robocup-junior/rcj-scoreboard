"""``{% clash_notices %}``: the shared clash notices above a scheduling page (Q6-5)."""

from django import template
from django.template.loader import render_to_string
from django.utils.html import format_html, format_html_join

from core.roles import Cap

register = template.Library()


@register.simple_tag(takes_context=True)
def clash_notices(context, stage=None):
    """The open clash notices of the leagues the caller may schedule (of ``stage`` only, when
    given). The shell already loaded the leagues and the caller's caps for each (``nav_caps``),
    so nothing is read for people who may not schedule."""
    tournament = context.get("tournament")
    editable = {
        league.pk
        for league in context.get("nav_tournament_leagues", [])
        if Cap.SCHEDULE_EDIT in getattr(league, "nav_caps", ())
    }
    if tournament is None or tournament.is_archived or not editable:
        return ""
    from soccer.schedule.clash_notices import open_notices

    notices = open_notices(tournament, editable, stage=stage)
    if not notices:
        return ""
    return format_html(
        '<div class="clash-notices" data-clash-notices>{}</div>',
        format_html_join(
            "",
            "{}",
            (
                (
                    render_to_string(
                        "components/clash_notice.html", {"notice": n, "actionable": True}
                    ),
                )
                for n in notices
            ),
        ),
    )
