"""Project ``FORM_RENDERER``: Bootstrap classes on every widget and a shared ``{{ form }}`` layout."""

from django import forms
from django.forms.renderers import TemplatesSetting


class RcjBoundField(forms.BoundField):
    def build_widget_attrs(self, attrs, widget=None):
        attrs = super().build_widget_attrs(attrs, widget)
        widget = widget or self.field.widget
        if widget.is_hidden:
            return attrs
        # CheckboxSelectMultiple subclasses RadioSelect, not Select, so it lands here too.
        if isinstance(widget, (forms.CheckboxInput, forms.RadioSelect)):
            css = "form-check-input"
        elif isinstance(widget, forms.Select):
            css = "form-select"
        else:
            css = "form-control"
        if self.errors:
            css += " is-invalid"
        attrs["class"] = f"{attrs.get('class', '')} {css}".strip()
        return attrs


class RcjFormRenderer(TemplatesSetting):
    form_template_name = "forms/rcj_form.html"
    bound_field_class = RcjBoundField


def form_error_text(form, *, sep: str = "; ") -> str:
    """Flatten every error message on ``form`` into one string."""
    return sep.join(str(error) for errors in form.errors.values() for error in errors)
