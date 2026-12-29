from django import template
from django.forms.boundfield import BoundField
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

register = template.Library()


@register.filter(name="error_id")
def error_id(field):
    """The id of ``field``'s error message element.

    Checkbox and radio groups have an empty ``id_for_label``, so they fall back to
    the field's own id rather than sharing a bare ``_errors``.
    """
    return f"{field.id_for_label or field.auto_id}_errors"


@register.filter(name="render_with_error_aria")
def render_with_error_aria(field):
    """Render ``field`` with ``aria-invalid`` / ``aria-describedby`` pointing at its errors."""
    if not isinstance(field, BoundField):
        return field
    attrs = {}
    if field.errors:
        attrs["aria-invalid"] = "true"
        attrs["aria-describedby"] = error_id(field)
    widget = field.as_widget(attrs=attrs)
    # Match BoundField.__str__: correcting an error must not lose the original value.
    if field.field.show_hidden_initial:
        return widget + field.as_hidden(only_initial=True)
    return widget


@register.filter
def folded(open_sections, key):
    """Whether the section ``key`` of the volunteer page starts folded."""
    return key not in (open_sections or ())


@register.filter
def region_names(codes):
    """A stored region list as names, comma-joined, home region first."""
    from core.affiliation import regions_text

    return regions_text(codes)


@register.filter
def as_choices(choices):
    """``names|as_choices``: ``(value, label)`` pairs for a ``{% picklist %}``. A dict gives its
    items, a plain name is its own value and label, a pair (or a ``(heading, [rows])`` group)
    stays as it is."""
    items = choices.items() if isinstance(choices, dict) else choices or ()
    return [(item, item) if isinstance(item, str) else tuple(item) for item in items]


@register.filter
def with_none(choices, label):
    """``choices|with_none:"All"``: the choices of a single ``{% picklist %}`` with a first
    "none" row (value ``""``) named ``label`` (the rest as :func:`as_choices` makes them)."""
    return [("", label), *as_choices(choices)]


@register.filter
def pairs(objects, attrs):
    """``objects|pairs:"key,label"``: ``(value, label)`` choices read from each object's (or
    dict's) two named attributes."""
    value, label = attrs.split(",")

    def get(obj, name):
        return obj[name] if isinstance(obj, dict) else getattr(obj, name)

    return [(get(o, value), get(o, label)) for o in objects or ()]


@register.filter
def and_choice(choices, pair):
    """``choices|and_choice:"tour:Whole tournament"``: the choices with one more row at the end
    (value and label split at the first colon)."""
    value, label = pair.split(":", 1)
    return [*choices, (value, label)]


@register.filter
def get_item(mapping, key):
    """``mapping[key]`` or None, for a key a template builds (``rows|get_item:"wishes"``)."""
    return mapping.get(key) if mapping else None


@register.filter
def saved_when(saved_at, tz_name, now=None) -> str:
    """When a saved filter was last changed: 'just now', 'from today, 18:40 CET', etc."""
    import datetime
    import zoneinfo

    from django.utils import timezone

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


@register.filter
def seen(person, tournament) -> str:
    """The ``seen`` token a decide form on ``person`` posts."""
    from core.people.approval import seen_state

    return seen_state(person, tournament.approval_mode)


@register.filter
def artwork_link(value, tournament):
    """``value`` as a link to ``tournament:artwork_file`` when it names a tournament artwork file."""
    from django.urls import reverse
    from django.utils.html import format_html

    from core.artwork_files import owned

    if tournament is None or not owned(value, tournament.pk):
        return value
    url = reverse("tournament:artwork_file", kwargs={"slug": tournament.slug, "file": value})
    return format_html('<a href="{}" download>{}</a>', url, value)
