from django import template
from django.forms.boundfield import BoundField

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
    return field.as_widget(attrs=attrs)


@register.filter
def region_names(codes):
    """A stored region list as names, comma-joined, home region first."""
    from core.affiliation import regions_text

    return regions_text(codes)
