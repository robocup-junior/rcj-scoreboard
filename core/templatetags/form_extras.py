from django import template
from django.forms.boundfield import BoundField

register = template.Library()


@register.filter(name="render_with_error_aria")
def render_with_error_aria(field):
    """Render ``field`` with ``aria-invalid`` / ``aria-describedby`` pointing at its errors."""
    if not isinstance(field, BoundField):
        return field
    attrs = {}
    if field.errors:
        attrs["aria-invalid"] = "true"
        attrs["aria-describedby"] = f"{field.id_for_label}_errors"
    return field.as_widget(attrs=attrs)


@register.filter
def region_names(codes):
    """A stored region list as names, comma-joined, home region first."""
    from core.affiliation import regions_text

    return regions_text(codes)
