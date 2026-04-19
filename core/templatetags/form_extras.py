"""Template helpers for form rendering.

Currently only provides :func:`render_with_error_aria`, which re-renders
a Django ``BoundField`` with ``aria-invalid="true"`` and
``aria-describedby`` pointing at the error block when the field has
errors. Used by ``templates/tournament/_form_field.html``; the goal is
to keep the partial declarative (no widget attrs munging in Python
forms) while still emitting accessible markup for screen readers.
"""

from django import template
from django.forms.boundfield import BoundField

register = template.Library()


@register.filter(name="render_with_error_aria")
def render_with_error_aria(field):
    """Return ``field`` rendered with ARIA error attributes when errors exist.

    The BoundField is rendered via ``as_widget`` with the extra attrs;
    when no errors are present, callers should render the field with the
    normal ``{{ field }}`` shortcut instead.
    """
    if not isinstance(field, BoundField):
        return field
    attrs = {}
    if field.errors:
        attrs["aria-invalid"] = "true"
        attrs["aria-describedby"] = f"{field.id_for_label}_errors"
    return field.as_widget(attrs=attrs)
