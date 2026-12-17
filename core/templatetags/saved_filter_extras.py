import datetime
import zoneinfo

from django import template
from django.utils import timezone

register = template.Library()


@register.filter
def saved_when(saved_at, tz_name, now=None) -> str:
    """When a saved filter was last changed: "just now", "from today, 18:40 CET", "from 3 Mar, 18:40 CET".

    Days are counted in the tournament time zone ``tz_name`` (the site's when empty); ``now`` is for tests.
    """
    now = now or timezone.now()
    if now - saved_at < datetime.timedelta(minutes=1):
        return "just now"
    tz = zoneinfo.ZoneInfo(tz_name) if tz_name else timezone.get_current_timezone()
    local = saved_at.astimezone(tz)
    days_ago = (now.astimezone(tz).date() - local.date()).days
    if days_ago == 0:
        day = "today"
    elif days_ago == 1:
        day = "yesterday"
    else:
        day = f"{local.day} {local:%b}"
    return f"from {day}, {local:%H:%M %Z}"
