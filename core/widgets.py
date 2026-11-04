"""Team and region pickers that opt in to ``static/js/select-list.js``.

The script adds a search box, keeps ticked items on top and shows an "N selected" count.
Without JavaScript the plain list is unchanged.
"""

from django import forms


class SelectListCheckboxes(forms.CheckboxSelectMultiple):
    """Checkbox group whose wrapper carries ``data-select-list``."""

    template_name = "widgets/select_list_checkboxes.html"


class SelectListMultiple(forms.SelectMultiple):
    """``<select multiple>`` that carries ``data-select-list``."""

    def __init__(self, attrs=None, choices=()):
        super().__init__(attrs={**(attrs or {}), "data-select-list": True}, choices=choices)
