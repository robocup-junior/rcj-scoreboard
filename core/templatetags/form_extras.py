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
def region_name(slug):
    """The RCJ region's name for a stored slug (blank for none)."""
    from core.affiliation import region_name as lookup

    return lookup(slug or "")
