"""Hand-in deadlines and their zone (P-M13, FA-2 a, U-ZONE-LABEL).

A deadline is one instant. The host reads and writes it in a zone: "Anywhere on Earth" (UTC-12,
so a deadline of "23:59 on the 7th" is met by every team while it is still the 7th somewhere)
or the tournament's own zone. ``DocumentConfig.deadline_aoe`` remembers which one the host used,
and every display names it. A viewer whose own zone differs also gets their local reading,
added in the browser (``static/js/deadline_local.js``) from the ``data-deadline`` instant."""

from datetime import timedelta, timezone

from django.utils import timezone as dj_timezone
from django.utils.html import format_html

from core.models import tournament_tz

#: Anywhere on Earth: UTC-12.
AOE = timezone(timedelta(hours=-12), "AoE")
AOE_LABEL = "AoE"


def deadline_text(deadline, aoe, tournament) -> str:
    """``Fri 7 Nov 23:59 AoE`` (or ``... Europe/Berlin``): the deadline in the zone it was set in."""
    tz = AOE if aoe else tournament_tz(tournament)
    local = dj_timezone.localtime(deadline, tz)
    return f"{local:%a} {local.day} {local:%b %H:%M} {AOE_LABEL if aoe else tournament.timezone}"


def deadline_html(deadline, aoe, tournament):
    """The deadline as a span the page script extends with the viewer's local reading."""
    if not deadline:
        return ""
    tz = AOE if aoe else tournament_tz(tournament)
    offset = dj_timezone.localtime(deadline, tz).utcoffset()
    return format_html(
        '<span class="deadline" data-deadline="{}" data-zone-offset="{}">{}</span>',
        deadline.isoformat(),
        int(offset.total_seconds() // 60),
        deadline_text(deadline, aoe, tournament),
    )
