from django import template

from core.widgets import PickList

register = template.Library()


@register.simple_tag
def picklist(name, choices, selected=(), **options):
    """Render a pick list outside a form field.

    ``{% picklist "teams" groups selected=ids group="all" noun="teams" option_attrs=attrs id="x" %}``
    ``choices`` is as for :class:`core.widgets.PickList`; ``id`` becomes the wrapper id and the
    prefix of the checkbox ids.
    """
    attrs = {"id": options.pop("id")} if "id" in options else None
    return PickList(choices=choices, **options).render(name, list(selected), attrs)
