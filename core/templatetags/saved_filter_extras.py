import datetime
import zoneinfo

from django import template
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

register = template.Library()


@register.filter
def saved_when(saved_at, tz_name, now=None) -> str:
    """When a saved filter was last changed: "just now", "from today, 18:40 CET", "from 3 Mar, 18:40 CET".

    Days are counted in the tournament time zone ``tz_name`` (the site's when empty); ``now`` is for tests.
    """
    now = now or timezone.now()
    if now - saved_at < datetime.timedelta(minutes=1):
        return _("just now")
    tz = zoneinfo.ZoneInfo(tz_name) if tz_name else timezone.get_current_timezone()
    local = saved_at.astimezone(tz)
    days_ago = (now.astimezone(tz).date() - local.date()).days
    clock = f"{local:%H:%M %Z}"
    if days_ago == 0:
        return _("from today, %(time)s") % {"time": clock}
    if days_ago == 1:
        return _("from yesterday, %(time)s") % {"time": clock}
    day = date_format(local, pgettext("date format", "j M"))
    return _("from %(day)s, %(time)s") % {"day": day, "time": clock}
