"""Project-wide form rendering (FORM_RENDERER).

The app ships Bootstrap 5 + rcj-theme.css, whose input styling keys off
the standard ``form-control`` / ``form-select`` / ``form-check-input``
classes — but Django widgets carry no classes by default, so every form
rendered with ``{{ field }}`` or ``{{ form }}`` fell back to unstyled
browser-default inputs.

This module wires the stock Django 5.2+ customization points (no
third-party form package):

- :class:`RcjBoundField` injects the matching Bootstrap class into every
  visible widget (plus ``is-invalid`` when the field has errors), so the
  classes live in exactly one place instead of per-form ``attrs={...}``
  duplication.
- :class:`RcjFormRenderer` extends ``TemplatesSetting`` (which makes the
  templates swappable through normal template resolution; requires
  ``django.forms`` in INSTALLED_APPS) and points ``{{ form }}`` at
  ``forms/rcj_form.html``, which reuses the same field partial as the
  hand-rolled pages (``tournament/_form_field.html``).
"""

from django import forms
from django.forms.renderers import TemplatesSetting


class RcjBoundField(forms.BoundField):
    def build_widget_attrs(self, attrs, widget=None):
        attrs = super().build_widget_attrs(attrs, widget)
        widget = widget or self.field.widget
        if widget.is_hidden:
            return attrs
        if isinstance(widget, (forms.CheckboxInput, forms.RadioSelect)):
            # Single checkbox plus the grouped checkbox/radio widgets.
            # CheckboxSelectMultiple subclasses RadioSelect (a ChoiceWidget,
            # *not* a Select), so it must be matched here — otherwise it
            # falls through to ``form-control`` and Bootstrap renders each
            # checkbox as a full-width text-input box.
            css = "form-check-input"
        elif isinstance(widget, forms.Select):
            # Covers NullBooleanSelect / SelectMultiple subclasses too.
            css = "form-select"
        else:
            # Text-likes, numbers, dates, textareas, file inputs.
            css = "form-control"
        if self.errors:
            css += " is-invalid"
        existing = attrs.get("class", "")
        attrs["class"] = f"{existing} {css}".strip()
        return attrs


class RcjFormRenderer(TemplatesSetting):
    form_template_name = "forms/rcj_form.html"
    bound_field_class = RcjBoundField
